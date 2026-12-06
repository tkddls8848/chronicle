"""동시 첫 요청은 어휘 색인이 완성될 때까지 기다린다."""
import threading

from backend.search import lexical_retriever


def test_concurrent_first_requests_do_not_see_an_empty_corpus(monkeypatch):
    entered=threading.Event()
    release=threading.Event()
    second_started=threading.Event()
    second_done=threading.Event()
    results=[]
    def load():
        entered.set()
        assert release.wait(2)
        return [{'api_id':'1','title':'민원정책 질의응답','description':'민원 안내'}], 'test'
    monkeypatch.setattr(lexical_retriever,'_load_current_corpus',load)
    retriever=lexical_retriever.LexicalRetriever()
    first=threading.Thread(target=lambda:results.append(retriever.search('민원정책 질의응답')))
    def second_request():
        second_started.set()
        results.append(retriever.search('민원정책 질의응답'))
        second_done.set()
    second=threading.Thread(target=second_request)
    first.start()
    assert entered.wait(1)
    second.start()
    assert second_started.wait(1)
    try:
        assert not second_done.wait(.1), '완료 전 빈 코퍼스를 반환했습니다.'
    finally:
        release.set()
        first.join(2)
        second.join(2)
    assert len(results)==2 and all([r['api_id'] for r in rows]==['1'] for rows in results)
