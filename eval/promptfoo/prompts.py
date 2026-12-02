"""지시문 판 — promptfoo 행렬의 prompts 축. 판마다 (system, user) 메시지를 만든다.

  current         운영 추출 메시지 그대로 = app/llm.extract_messages(그 철 양식의 색인 스키마, 첫 쪽 OCR 줄)
                  (https://github.com/reddol18/docflow/issues/165). 스키마 지시문 + 입력 경계(EXTRACT_BOUNDARY) +
                  <ocr-꼬리> 블록(꼬리는 호출마다 새 무작위 값). 실제 철·김해 합성 철은 app/field_schemas/gimhae.yaml,
                  새 양식 합성 철(agency1990·draft2000, https://github.com/reddol18/docflow/issues/139)은 common.schema_of(철).
                  2026-12-03 전(#165 전) 결과의 current는 입력 경계·구분자 없이 보낸 글자라 그 뒤 결과와 바로 비교하지 않는다
                  (docs/design.md '모델 비교 하네스 기준선').
  before_ocr_fix  OCR 오독 교정·제목·수신 지시가 없던 처음 판 (김해 지시문의 옛 글자, 입력 경계 없이 OCR 글자 그대로 — 기록용)
판의 글자는 eval/prompt_versions.py. 새 판을 시험하려면 거기 하나 더 두고, 여기 함수와 promptfooconfig.yaml prompts에 넣는다.
app.llm(openai·DB 모듈)은 current 메시지를 만들 때만 불러온다 — check.py가 문서마다 새로 띄우는 Python에서 SCHEMA만 가볍게 읽도록.
"""
import common
from prompt_versions import OLD

from app import fields

SCHEMA = fields.load(common.SCHEMA_FILE)  # 김해 (실제 철·form 없는 옛 합성 철)


def messages_of(name, vol, doc_id):
    """판·철·문서 → 보낼 메시지 [system, user]"""
    if name == "current":
        from app import llm  # noqa: PLC0415 — 무거운 모듈은 부를 때만

        msgs = llm.extract_messages(common.schema_of(vol), common.ocr(vol, doc_id)["lines"])
        if msgs is None:  # prompt 칸이 없는 칸 정의 — 운영은 부르지 않는다. 하네스는 조용히 넘기지 않고 멈춘다
            raise ValueError(f"{vol}: 칸 정의에 prompt 칸이 없어 추출 메시지를 만들 수 없음")
        return msgs
    if name == "before_ocr_fix":
        return [{"role": "system", "content": OLD},
                {"role": "user", "content": common.user_text(vol, doc_id)}]
    raise KeyError(name)


def _messages(name, context):
    v = context["vars"]
    return messages_of(name, v["vol"], v["doc_id"])


def current(context):
    return _messages("current", context)


def before_ocr_fix(context):
    return _messages("before_ocr_fix", context)
