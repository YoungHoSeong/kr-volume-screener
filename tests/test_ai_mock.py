"""AI 브리핑 목 테스트 (API 호출 없이): python -I tests/test_ai_mock.py"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai_brief as A

calls = []


def fake(payload):
    calls.append(payload)
    if len(calls) == 1:   # 첫 응답은 pause_turn
        return {"stop_reason": "pause_turn", "content": [
            {"type": "server_tool_use", "id": "s1", "name": "web_search", "input": {"query": "펌텍코리아 공시"}},
            {"type": "text", "text": "## 한 줄 요약\n검증 통과 눌림목 1종목.\n",
             "citations": [{"url": "https://example.com/a", "title": "기사 A"}]}]}
    return {"stop_reason": "end_turn", "content": [
        {"type": "text", "text": "## 관찰 종목\n### 펌텍코리아 (251970) — 눌림목, 78점\n- **무효화** 66,800 (규칙 기반 참고치)\n"
                                 "\n===TELEGRAM===\n펌텍코리아 눌림목 78점, 무효화 66,800.\n규칙 기반 스크리닝과 AI 요약이며 투자 권유가 아닙니다.",
         "citations": [{"url": "http://insecure.example", "title": "http 링크는 제외"}]}]}


ctx = A.build_context(Path("/tmp/scr_out"))
assert "전략별_후보" in ctx and ctx["전략별_후보"]["pullback"]["후보"], "pullback 후보 포함"
json.dumps(ctx, ensure_ascii=False, default=str)
brief, tele, src = A.run_brief(ctx, caller=fake)
assert len(calls) == 2 and calls[1]["messages"][-1]["role"] == "assistant", "pause_turn 이어받기"
assert calls[0]["tools"][0]["type"] == "web_search_20250305"
assert "===TELEGRAM===" not in brief and "펌텍코리아" in brief
assert tele.startswith("펌텍코리아")
assert src == [{"title": "기사 A", "url": "https://example.com/a"}], src
# 프록시가 도구를 거부하면 검색 없이 재시도
c2 = []
def no_tools(payload):
    c2.append(payload)
    if "tools" in payload:
        raise RuntimeError("API 400: tools are not supported")
    return {"stop_reason": "end_turn", "content": [{"type": "text", "text": "## 한 줄 요약\n검색 없음"}]}
b2, _, _ = A.run_brief(A.build_context(Path("/tmp/scr_out")), caller=no_tools)
assert len(c2) == 2 and "tools" not in c2[1] and "확인 불가" in c2[1]["messages"][0]["content"]
# 게이트웨이: 다양한 data 모양에서 답 추출
assert A.gateway_text("abc") == "abc"
assert A.gateway_text({"content": "x"}) == "x"
assert A.gateway_text({"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}) == "ab"
assert A.gateway_text({"choices": [{"message": {"content": "y"}}]}) == "y"
assert A.gateway_text({"message": {"content": "z"}}) == "z"
seen = {}
def gw(system, user):
    seen["system"], seen["user"] = system, user
    return "## 한 줄 요약\n게이트웨이\n===TELEGRAM===\n짧은 요약"
b3, t3, s3 = A.run_brief_gateway(A.build_context(Path("/tmp/scr_out")), caller=gw)
assert b3.startswith("## 한 줄 요약") and t3 == "짧은 요약" and s3 == [] and "웹 검색을 쓸 수 없다" in seen["user"]
print("ctx chars", len(seen["user"]))
print(brief); print("---"); print(tele); print("OK")
