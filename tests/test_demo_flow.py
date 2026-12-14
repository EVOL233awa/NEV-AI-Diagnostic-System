"""用新进程运行隔离演示，覆盖本地检索、真实 HTTP 路由与恢复演练。"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any


def test_demo_flow() -> None:
    root = Path(__file__).resolve().parents[1]
    subprocess.run([sys.executable, '-I', '-X', 'utf8', str(Path(__file__).resolve())],
                   cwd=root, check=True, timeout=90, env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})


def exercise(app: Any, **kwargs: Any) -> None:
    from fastapi.testclient import TestClient
    from backend import backup, config

    with TestClient(app) as client:
        def login(name: str) -> dict[str, str]:
            result = client.post('/api/auth/login', json={'username': name, 'password': name})
            return {'Authorization': 'Bearer ' + result.json()['token']}

        owner = login('user001')
        staff = login('staff001')
        second = login('staff002')
        admin = login('admin')
        assert client.get('/api/health').json()['demo'] is True
        def post(url: str, data: dict, headers: dict[str, str] = staff) -> dict:
            response = client.post('/api/' + url, json=data, headers=headers)
            assert response.is_success, (url, response.text)
            return response.json()

        def send(message: str) -> tuple[int, str]:
            sid = post('chat/sessions', {'title': '演示工单'}, owner)['id']
            response = client.post(f'/api/chat/sessions/{sid}/send', headers=owner, json={'content': message})
            assert response.is_success
            return sid, response.text

        sid, result = send('充到80%后变慢')
        assert '模拟响应' in result and 'event: diag_final' in result and 'needs_visit' in result
        pending, result = send('充电慢')
        assert 'pending_question' in result
        answer = client.post(f'/api/chat/sessions/{pending}/answers', headers=owner,
                             json={'answers':[{'id':'period','value':'低电量时也慢'}]})
        assert 'insufficient' in answer.text
        danger, result = send('车底现在冒烟了')
        assert 'event: safety' in result and 'diag_final' not in result
        assert 'safety' in client.get(f'/api/chat/sessions/{danger}/messages', headers=owner).text
        wanted = (datetime.now() + timedelta(days=1)).isoformat()
        blocked = client.post('/api/appointments', headers=owner,
                              json={'session_id': danger, 'appointment_time': wanted})
        assert blocked.status_code == 409
        post(f'chat/sessions/{danger}/safety/correct', {}, owner)
        post(f'chat/sessions/{danger}/safety', {'content': '现在车底有浓烟'}, owner)
        history = client.get(f'/api/chat/sessions/{danger}/messages', headers=owner).json()['messages']
        assert [m['safety']['status'] for m in history if m['role'] == 'safety'] == ['corrected', 'active']
        assert 'event: error' in send('模拟超时')[1]
        direct = post('work-orders', {'customer_name':'临时接待', 'contact_authorized':False})
        post(f"work-orders/{direct['id']}/arrive", {})
        post(f"work-orders/{direct['id']}/complete", {'repair_result':'已记录', 'simplified':True})
        vehicles = client.get('/api/vehicles', headers=owner).json()['vehicles']
        for trim, wrong in [('长续航版','标准版'),('标准版','长续航版')]:
            vehicle = next(v for v in vehicles if v['trim_name']==trim)
            hits = post('kb/search', {'vehicle_id':vehicle['id'],'query':'充电慢','top_k':20}, admin)['results']
            assert any(trim in h['document'] for h in hits) and not any(wrong in h['document'] for h in hits)
        assert all(h['scope_match']=='general' for h in post('kb/search', {'query':'充电慢'}, admin)['results'])
        appt = post('appointments', {'session_id': sid, 'appointment_time': wanted, 'note': '请核对充电记录'}, owner)
        oid = post(f"appointments/{appt['id']}/accept", {})['work_order_id']
        linked = client.get(f"/api/appointments/{appt['id']}", headers=staff).json()
        assert linked['work_order_id'] == oid
        detail = client.get(f'/api/work-orders/{oid}', headers=staff).json()
        assert detail['appointment_note'] == '请核对充电记录'
        assert detail['diagnostic_sources'] and 'evidence_ids' not in str(detail['ai_diag'])
        path = f'work-orders/{oid}/'
        post(path+'arrive', {})
        csv = b'code,label,value,unit\nP0A80,SOC,42,%\n'
        base = '/api/inspection-reports'
        upload = client.post(base, headers=staff, data={'order_id':oid}, files={'file':('demo.csv',csv,'text/csv')})
        assert upload.status_code == 201, upload.text
        report = upload.json()
        assert report['entries'] and report['order_id']==oid
        rid = report['id']
        assert client.get(f'{base}/{rid}/file',headers=staff).content == csv
        confirmed = post(f'inspection-reports/{rid}/confirm', {})
        assert post(f'inspection-reports/{rid}/confirm', {})['already_confirmed']
        assert client.get(f'/api/work-orders/{oid}', headers=staff).json()['inspection_facts'] == [confirmed['summary']]
        post(path+'inspect', {'facts':['补充检查']})
        assert client.get(f'/api/work-orders/{oid}', headers=staff).json()['inspection_facts'] == [confirmed['summary'], '补充检查']
        post(path+'hypotheses', {'title':'高电量阶段充电功率回落','state':'excluded'})
        post(path+'complete', {'repair_result':'检测与主诉不一致','simplified':True})
        post(path+'correct', {'corrected_result':'已核实实际发生在低电量阶段'})
        post(path+'review', {'approved':True}, admin)
        post(path+'follow-up', {'result':'复发'})
        rework = post(path+'rework', {'note':'再次到店'})
        revisit = client.get(f"/api/work-orders/{rework['id']}", headers=staff).json()
        assert revisit['rework_of_id'] == oid
        assert revisit['repairs'][0]['result'] == '已核实实际发生在低电量阶段'
        handoff = f"work-orders/{rework['id']}/"
        request = post(handoff+'transfers', {'reason': '工作安排冲突'})['transfers'][0]
        staff_list = client.get('/api/work-orders/techs', headers=admin).json()['technicians']
        assert {t['username'] for t in staff_list} == {'staff001', 'staff002'}
        recipient = next(t for t in staff_list if t['username'] == 'staff002')
        result = post(handoff+f"transfers/{request['id']}/approve", {'tech_id':recipient['id']}, admin)
        assert result['assigned_tech_id'] == recipient['id']
        for actor in [staff, admin]:
            assert client.post('/api/'+handoff+'arrive', headers=actor, json={}).status_code in (403,404)
        assert post(handoff+'arrive', {}, second)['status'] == 'arrived'
        snapshot = backup.create_snapshot(config.DB_PATH, root=config.DATA_DIR/'test-backups')
        dest = config.DATA_DIR / 'restored'
        backup.restore_snapshot(snapshot.path, dest)
        with sqlite3.connect(dest/'data.db') as db:
            stored = db.execute('SELECT storage_path FROM inspection_reports WHERE id=? AND order_id=?',(rid,oid)).fetchone()
            assert (dest/'inspection'/stored[0]).read_bytes() == csv
            assert db.execute('SELECT rework_of_id FROM work_orders WHERE id=?',(rework['id'],)).fetchone() == (oid,)
        db.close()
        print('PASS: 6 scenarios, vehicle filters, attachment restore and rework linkage')


if __name__ == '__main__':
    import uvicorn
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from backend.demo import run
    uvicorn.run = exercise
    run(8610)
