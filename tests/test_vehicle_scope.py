"""同一检索词不能跨车型、跨审核状态引用。"""
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.core.dtc import lookup_chunks
from backend.db.models import KbChunk, KbDocument, VehicleProfile
from backend.rag import retrieve, vehicle_scope


@pytest.mark.parametrize('field,value', [('trim_name', ''), ('trim_name', '标准版'), ('model_year', '2023'),
                                         ('model_name', 'Y'), ('brand', '另一品牌'), ('power_type', 'PHEV')])
def test_missing_or_wrong_config(field: str, value: str) -> None:
    car = VehicleProfile(brand='演示', model_name='X', model_year='2024', trim_name='长续航版', power_type='EV')
    scope = dict(brand='演示', series='X', model_year='2024', trim='长续航版', power_type='ev')
    assert vehicle_scope.matches(scope, car)
    setattr(car, field, value)
    assert not vehicle_scope.matches(scope, car)
    assert not vehicle_scope.matches(scope, None)
    assert vehicle_scope.matches(None, car)


@pytest.mark.parametrize('vector', [True, False])
def test_scope_before_rerank(db_session: Session, monkeypatch: pytest.MonkeyPatch, vector: bool) -> None:
    car = VehicleProfile(brand='演示', trim_name='标准版')
    ranked = []
    for i, scope in enumerate([{'trim':'高配'}, {'review_status':'pending'}, {'review_status':'rejected'},
                               {'trim':'标准版', 'review_status':'approved'}, None]):
        doc = KbDocument(title=f'范围{i}', category='dtc', applicability=scope)
        db_session.add(doc)
        db_session.flush()
        chunk = KbChunk(document_id=doc.id, section_path='P1XYZ', content='范围测试')
        db_session.add(chunk)
        db_session.flush()
        ranked.append((chunk.id, 1.0))
    monkeypatch.setattr(retrieve.vecstore, 'ensure_vec_table', lambda db: vector)
    monkeypatch.setattr(retrieve.Embedder, 'embed', lambda *a: [[1.0]])
    monkeypatch.setattr(retrieve.vecstore, 'knn_search', lambda *a: ranked)
    monkeypatch.setattr(retrieve.bm25_index, 'search', lambda *a, **kw: ranked)
    def rerank(query: str, rows: list[retrieve.RetrievedChunk]) -> list[retrieve.RetrievedChunk]:
        assert [r.document_title for r in rows] == ['范围3','范围4']
        return rows
    assert len(retrieve.search(db_session, '范围测试', vehicle=car, reranker=rerank)) == 2
    assert [c['doc_title'] for c in lookup_chunks(db_session, 'P1XYZ', vehicle=car)] == ['范围3','范围4']
    assert [c['doc_title'] for c in lookup_chunks(db_session, 'P1XYZ')] == ['范围4']


def test_scope_edit_review(client: TestClient, db_session: Session, admin_headers: dict[str,str],
                           staff_headers: dict[str,str]) -> None:
    doc = KbDocument(title='仅用于审核流程测试')
    db_session.add(doc)
    db_session.commit()
    url = f'/api/kb/documents/{doc.id}'
    data: dict[str,Any] = {'applicability': {'series': 'X', 'trim': 'A', 'source_version': 'V1'}}
    assert client.patch(url, headers=staff_headers, json=data).status_code == 403
    edited = client.patch(url, headers=admin_headers, json=data).json()['applicability']
    assert edited['review_status'] == 'pending'
    for state in ('approved', 'rejected'):
        reviewed = client.post(url+'/review', headers=admin_headers, json={'status':state}).json()['applicability']
        assert reviewed['review_status'] == state and reviewed['reviewed_by']
        assert reviewed['trim'] == 'A' and reviewed['source_version'] == 'V1'
