import copy
import json

import pytest

from backend.indexing.index_builder import _build_search_chunks, _extract_metadata, text_hash
from backend.search.lexical_retriever import _doc_tokens, tokenize


def _with_profiles(doc):
    doc['file_profiles'] = {'자전거.csv': {
        'mode': 'sample', 'profiled_at': '2026-10-11T00:00:00Z', 'status': 'ok',
        'format': 'csv', 'encoding': 'utf-8', 'content_length': 1000, 'observed_rows': 2,
        'url': 'https://example.com/private', 'error': None,
        'columns': [
            {'name': '보관소 명칭', 'type': 'string', 'missing_ratio': 0.0, 'distinct_count': 2},
            {'name': '데이터기준일자', 'type': 'date', 'missing_ratio': 0.0, 'distinct_count': 1,
             'minimum': '2026-10-01', 'maximum': '2026-10-01',
             'top_values': [{'value': '2026-10-01', 'count': 2}]},
            {'name': '거치대수', 'type': 'integer', 'missing_ratio': 0.0, 'distinct_count': 2,
             'minimum': 10, 'maximum': 20, 'mean': 15},
        ],
        'constant_columns': ['데이터기준일자'],
        'sample_rows': {'columns': ['보관소 명칭', '데이터기준일자', '거치대수'],
                        'rows': [['시청', '2026-10-01', '10'], ['역', '2026-10-01', '20']]},
    }}
    return doc


@pytest.fixture
def profiled_document(file_data_document):
    return _with_profiles(file_data_document)


# 파일데이터는 두 폴더로 나뉘지만 파일 프로파일은 둘 다 같은 계약으로 낸다.
FILE_DATA_KINDS = [('file_data_document', 'fileData_csv'), ('file_data_api_document', 'fileData_api')]


@pytest.mark.parametrize('fixture_name, source', FILE_DATA_KINDS)
def test_detail_profiles(client_with_new_document_types, apidata_root_with_new_document_types, request, fixture_name, source):
    document = _with_profiles(request.getfixturevalue(fixture_name))
    path = apidata_root_with_new_document_types / source / f"{document['api_id']}.json"
    path.write_text(json.dumps(document, ensure_ascii=False), encoding='utf-8')
    response = client_with_new_document_types.get(f"/services/{source}:{document['api_id']}")
    assert response.status_code == 200
    [profile] = response.json()['file_profiles']
    expected = copy.deepcopy(document['file_profiles']['자전거.csv'])
    del expected['url'], expected['error']
    expected['name'] = '자전거.csv'
    for column in expected['columns']:
        for key in ('minimum', 'maximum', 'mean'):
            column.setdefault(key, None)
        column.setdefault('top_values', [])
    assert profile == expected


def test_missing_profiles_are_empty(client_with_new_document_types):
    for service_id in ('fileData_csv:15000593', 'fileData_api:15076347', 'standard:15017322', 'openapi_new:15000001'):
        assert client_with_new_document_types.get('/services/' + service_id).json()['file_profiles'] == []


def test_profile_search_preserves_existing_chunks(profiled_document, tmp_path, monkeypatch):
    from backend.core import config

    monkeypatch.setattr(config, 'APIDATA_ROOT', tmp_path)
    (tmp_path / 'fileData_csv').mkdir()
    for operation in profiled_document['api_spec']['operations']:
        operation['response_fields'][1]['description'] = '보관소 명칭(한글)'
    original = copy.deepcopy(profiled_document)
    del original['file_profiles']
    before = _build_search_chunks(original)
    after = _build_search_chunks(profiled_document)
    assert [(kind, text_hash(text)) for kind, text in after if kind != 'file_profiles'] == [
        (kind, text_hash(text)) for kind, text in before
    ]
    text = '\n'.join(text for _, text in after)
    assert '거치대수' in text and '2026-10-01' in text
    profile_text = '\n'.join(text for kind, text in after if kind == 'file_profiles')
    assert '보관소 명칭' not in profile_text  # 기존 컬럼 설명에 있는 이름은 반복하지 않는다.
    assert profile_text.count('데이터기준일자') == 1
    meta = _extract_metadata(profiled_document, tmp_path / 'fileData_csv' / '15000593.json')
    assert set(tokenize('거치대수 2026-10-01')) <= set(_doc_tokens(meta))


def test_profile_boundary_rejects_malformed_values(profiled_document):
    from backend.catalog.file_profiles import file_profiles

    raw = profiled_document['file_profiles']['자전거.csv']
    raw.update(mode='unknown', status=[], observed_rows=True, content_length=-1,
               constant_columns=['데이터기준일자', {}, 'missing'])
    raw['columns'].extend([None, {'name': []}, {'name': 'bad', 'missing_ratio': 2,
        'distinct_count': -1, 'mean': float('nan'), 'minimum': {},
        'top_values': [{'value': str(i), 'count': i} for i in range(8)]}])
    raw['sample_rows'] = {'columns': ['a', 7], 'rows': [['x' * 300, 'y']] * 25}
    [profile] = file_profiles(profiled_document, 'fileData_csv')
    assert profile['mode'] is None and profile['status'] == 'unverified'
    assert profile['observed_rows'] is None and profile['content_length'] is None
    assert profile['constant_columns'] == ['데이터기준일자']
    bad = profile['columns'][-1]
    assert bad['missing_ratio'] is None and bad['distinct_count'] is None
    assert bad['mean'] is None and bad['minimum'] is None
    assert len(bad['top_values']) == 5
    assert profile['sample_rows']['columns'] == ['a']
    assert len(profile['sample_rows']['rows']) == 20
    assert profile['sample_rows']['rows'][0] == ['x' * 200]
    assert file_profiles(profiled_document, 'standard') == []
    assert file_profiles({'file_profiles': []}, 'fileData_csv') == []


@pytest.mark.parametrize('fixture_name, source', FILE_DATA_KINDS)
def test_profile_values_are_searchable(client_with_new_document_types, apidata_root_with_new_document_types, request, fixture_name, source):
    from backend import main

    document = _with_profiles(request.getfixturevalue(fixture_name))
    path = apidata_root_with_new_document_types / source / f"{document['api_id']}.json"
    path.write_text(json.dumps(document, ensure_ascii=False), encoding='utf-8')
    main.lexical_retriever.reload()
    for query in ('거치대수', '2026-10-01'):
        response = client_with_new_document_types.post('/search', json={'query': query, 'use_vector': False})
        assert response.status_code == 200
        assert response.json()['results'][0]['service_id'] == f"{source}:{document['api_id']}"


def test_partial_and_failed_profiles_do_not_invent_statistics():
    from backend.catalog.file_profiles import file_profiles

    doc = {'api_type': 'fileData_api', 'file_profiles': {'empty': {}, 'error': {
        'status': 'error', 'columns': [{'name': 'misleading'}],
    }}}
    profiles = file_profiles(doc, 'fileData_api')
    assert profiles[0]['columns'] == []
    assert profiles[0]['sample_rows'] == {'columns': [], 'rows': []}
    assert profiles[0]['observed_rows'] is None
    assert not any(kind == 'file_profiles' for kind, _ in _build_search_chunks(doc))


@pytest.mark.parametrize('fixture_name, source', FILE_DATA_KINDS)
def test_catalog_detail_adds_profiles(app_client, monkeypatch, tmp_path, request, fixture_name, source):
    from types import SimpleNamespace
    from backend import main
    from backend.core import config

    document = _with_profiles(request.getfixturevalue(fixture_name))
    monkeypatch.setattr(config, 'APIDATA_ROOT', tmp_path)
    directory = tmp_path / source
    directory.mkdir()
    (directory / f"{document['api_id']}.json").write_text(json.dumps(document), encoding='utf-8')
    monkeypatch.setattr(main.detail_provider, '_catalog_builder', lambda: SimpleNamespace(
        build=lambda service_id: {'service_id': service_id, 'source': {}}
    ))
    main.detail_provider._flat_files = None
    detail = main.detail_provider.get_detail(f"{source}:{document['api_id']}")
    assert detail['file_profiles'][0]['name'] == '자전거.csv'


def test_profiles_without_api_spec_and_sample_constant_fallback(profiled_document):
    profiled_document['api_spec'] = None
    del profiled_document['file_profiles']['자전거.csv']['columns'][1]['top_values']
    chunks = _build_search_chunks(profiled_document)
    assert '2026-10-01' in '\n'.join(text for _, text in chunks)
    assert not any(kind == 'endpoints' for kind, _ in chunks)
    assert not any(kind == 'file_profiles' for kind, _ in _build_search_chunks(profiled_document, 'standard'))
