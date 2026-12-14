"""接单事务、人员排期与工单转交，全部使用测试临时库。"""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from httpx import Response

Headers = dict[str, str]


@pytest.fixture(scope='module')
def colleague(client: TestClient, admin_headers: Headers) -> tuple[int, Headers]:
    account = 'dispatch_test2'
    created = client.post('/api/admin/users', headers=admin_headers, json={
        'username': account, 'role': 'staff',
    }).raise_for_status().json()
    login = client.post('/api/auth/login', json={'username': account, 'password': account}).raise_for_status()
    return created['id'], {'Authorization': 'Bearer ' + login.json()['token']}


def _book(client: TestClient, owner: Headers, day: int) -> str:
    appt = client.post('/api/appointments', headers=owner, json={
        'appointment_time': f'2038-05-{day:02d}T11:00',
    }).raise_for_status().json()
    return f"/api/appointments/{appt['id']}"


def _race(client: TestClient, first: tuple[str, Headers], second: tuple[str, Headers]) -> list[Response]:
    barrier = Barrier(2)

    def accept(item: tuple[str, Headers]) -> Response:
        path, headers = item
        barrier.wait(timeout=5)
        return client.post(path + '/accept', headers=headers, json={})

    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(accept, (first, second)))


def test_single_acceptance(client, owner_headers, staff_headers, admin_headers, colleague) -> None:
    path = _book(client, owner_headers, 1)
    results = _race(client, (path, staff_headers), (path, colleague[1]))
    assert sorted(r.status_code for r in results) == [200, 409]
    orders = client.get('/api/work-orders?date=2038-05-01', headers=admin_headers).json()
    assert orders['total'] == 1
    assert client.get(path, headers=owner_headers).json()['work_order_id'] == orders['orders'][0]['id']


def test_conflicting_acceptance_rolls_back(client, owner_headers, staff_headers, colleague) -> None:
    paths = [_book(client, owner_headers, 2) for _ in range(2)]
    results = _race(client, (paths[0], staff_headers), (paths[1], staff_headers))
    assert sorted(r.status_code for r in results) == [200, 409]
    failed = next(p for p, r in zip(paths, results) if r.status_code == 409)
    pending = client.get(failed, headers=owner_headers).json()
    assert pending['status'] == 'pending' and not pending['work_order_id'] and not pending['accepted_by']
    client.post(failed + '/accept', headers=colleague[1], json={}).raise_for_status()


def test_transfer_lifecycle(client, owner_headers, staff_headers, admin_headers, colleague) -> None:
    target, second = colleague
    appt = _book(client, owner_headers, 3)
    oid = client.post(appt + '/accept', headers=staff_headers, json={}).raise_for_status().json()['work_order_id']
    path = f'/api/work-orders/{oid}'
    original = client.get(path, headers=staff_headers).json()
    endpoint = path + '/transfers'
    reason = {'reason': '请假', 'note': '需继续核对报告'}
    assert client.post(endpoint, headers=staff_headers, json={**reason, 'tech_id': target}).status_code == 422
    assert client.post(endpoint, headers=admin_headers, json=reason).status_code == 403

    def apply() -> str:
        result = client.post(endpoint, headers=staff_headers, json=reason).raise_for_status().json()
        assert result['transfer_pending'] and result['assigned_tech_id'] == original['assigned_tech_id']
        return f"{endpoint}/{result['transfers'][0]['id']}"

    request = apply()
    assert client.post(endpoint, headers=staff_headers, json=reason).status_code == 409
    assert client.post(request + '/approve', headers=staff_headers, json={'tech_id': target}).status_code == 403
    client.post(request + '/withdraw', headers=staff_headers, json={}).raise_for_status()
    assert client.post(request + '/approve', headers=admin_headers, json={'tech_id': target}).status_code == 409
    request = apply()
    assert client.post(request + '/reject', headers=admin_headers, json={'note': ' '}).status_code == 422
    client.post(request + '/reject', headers=admin_headers, json={'note': '请先核对排班'}).raise_for_status()
    request = apply()
    queue = client.get('/api/work-orders?scope=transfers', headers=admin_headers).json()['orders']
    assert any(o['id'] == oid and o['transfer_pending'] for o in queue)
    busy = client.post('/api/work-orders', headers=second, json={
        'customer_name': '冲突车辆', 'appointment_time': original['appointment_time'],
    }).raise_for_status().json()
    assert client.post(request + '/approve', headers=admin_headers, json={'tech_id': target}).status_code == 409
    assert client.get(path, headers=staff_headers).json()['transfer_pending']
    client.post(f"/api/work-orders/{busy['id']}/cancel", headers=second, json={}).raise_for_status()
    result = client.post(request + '/approve', headers=admin_headers, json={'tech_id': target}).raise_for_status().json()
    assert result['assigned_tech_id'] == target and not result['transfer_pending']
    assert result['appointment_time'] == original['appointment_time'] and result['bay_no'] == original['bay_no']
    assert client.get(appt, headers=owner_headers).json()['accepted_by'] == original['assigned_tech_id']
    for actor in (staff_headers, admin_headers):
        assert client.post(path + '/arrive', headers=actor, json={}).status_code in (403, 404)
    client.post(path + '/arrive', headers=second, json={}).raise_for_status()
    client.post(endpoint, headers=second, json=reason).raise_for_status()
    ended = client.post(path + '/complete', headers=second, json={'repair_result':'检查完毕','simplified':True}).json()
    assert ended['transfers'][0]['status'] == 'closed' and not ended['transfer_pending']


def test_accept_bay_auto_for_staff_admin_can_pin(
    client, owner_headers, staff_headers, admin_headers, colleague
) -> None:
    """新工位规则：店员受理只能自动分配，管理员保留指定工位与人员。"""
    appt = client.post('/api/appointments', headers=owner_headers, json={
        'appointment_time': '2038-06-01T11:00',
    }).raise_for_status().json()
    refused = client.post(
        f"/api/appointments/{appt['id']}/accept", headers=staff_headers,
        json={'bay_no': '2'},
    )
    assert refused.status_code == 403, refused.text
    accepted = client.post(
        f"/api/appointments/{appt['id']}/accept", headers=staff_headers, json={},
    ).raise_for_status().json()
    order = client.get(
        f"/api/work-orders/{accepted['work_order_id']}", headers=admin_headers,
    ).json()
    assert order['bay_no'] in ('1', '2', '3')

    appt2 = client.post('/api/appointments', headers=owner_headers, json={
        'appointment_time': '2038-06-02T11:00',
    }).raise_for_status().json()
    pinned = client.post(
        f"/api/appointments/{appt2['id']}/accept", headers=admin_headers,
        json={'tech_id': colleague[0], 'bay_no': '3'},
    ).raise_for_status().json()
    pinned_order = client.get(
        f"/api/work-orders/{pinned['work_order_id']}", headers=admin_headers,
    ).json()
    assert pinned_order['bay_no'] == '3'
    assert pinned_order['assigned_tech_id'] == colleague[0]
