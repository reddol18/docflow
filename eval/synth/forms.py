"""합성 양식 목록과 양식별 칸 정의 파일 (https://github.com/reddol18/docflow/issues/139 조건 3).

그리기(render.py — Pillow·numpy)를 불러오지 않는 하네스(to_work·promptfoo·score·hw_compare)도 철의 양식(meta.json form)에 맞는
칸 정의를 고르게 여기 따로 둔다. render.py는 이 값을 그대로 다시 내보낸다 (render.FORMS·render.SCHEMA_FILE).
"""
# table1990: 1990년대 시청 시행문 표 양식 — 머리부가 표이고 오른쪽 결재란(담당·계장·과장·국장 등)의 직위 줄이 수신 줄과
# 같은 높이에 있어 OCR 한 줄에 섞인다 (https://github.com/reddol18/docflow/issues/168 조건 1)
FORMS = ("gimhae", "agency1990", "draft2000", "table1990")
# bundle.py --form mix가 고르는 양식 — table1990을 넣기 전 목록 그대로 (예전 mix 철이 같은 시드에서 같은 양식이게)
MIX_FORMS = ("gimhae", "agency1990", "draft2000")
DEFAULT_FORM = "gimhae"  # meta.json에 form이 없는 옛 철(synth-0.1·0.2)은 김해 양식
# 양식별 칸 정의 (app/field_schemas/ 파일 이름 — https://github.com/reddol18/docflow/issues/9 설정 검증을 시험이 돌린다).
# table1990은 운영 칸 정의(gimhae.yaml) 그대로 — 지시문이 말하는 '오른쪽 결재란이 한 줄에 섞임'을 그린 양식이라
# 운영 추출 경로와 같은 메시지로 잰다 (#168)
SCHEMA_FILE = {"gimhae": "gimhae.yaml", "agency1990": "synth_agency1990.yaml", "draft2000": "synth_draft2000.yaml",
               "table1990": "gimhae.yaml"}
# 운영 손글씨 칸(문서번호 일련번호·시행일자)을 손으로 쓰는 양식. draft2000은 두 칸이 인쇄 글자라 손글씨 판독 비교(hw_compare)에서 뺀다
HAND_PROD_FORMS = ("gimhae", "agency1990", "table1990")
# 철 이름 표시 (bundle.py): gimhae는 예전 이름 그대로(SYNTH<seed>-<연도>-<번호>), 새 양식은 시드 뒤에 붙인다
# — 같은 시드 다른 양식이 겹치지 않게
VOL_TAG = {"gimhae": "", "agency1990": "A", "draft2000": "D", "table1990": "T"}
# 난이도 (https://github.com/reddol18/docflow/issues/171): base = 예전 그대로(같은 시드 같은 쪽 이미지·정답),
# real = 실제 AI Hub 88 김해 철에 맞춘 어려운 판(흘림 일련번호·긴 수신과 결재란 낱말 잡음·늘린 제목 문형). real은 김해 양식만
DIFFICULTIES = ("base", "real")
DEFAULT_DIFFICULTY = "base"
HARD_FORMS = ("gimhae",)
DIFF_TAG = {"base": "", "real": "R"}  # 철 이름 시드 뒤 표시 — 같은 시드의 base 철과 겹치지 않게


def form_of(meta):
    """meta.json(dict)·synth_manifest 항목 → 양식. form이 없으면 김해 (옛 철 호환). 모르는 양식이면 ValueError"""
    form = (meta or {}).get("form") or DEFAULT_FORM
    if form not in FORMS:
        raise ValueError(f"모르는 양식 {form!r} (가능: {FORMS})")
    return form


def difficulty_of(meta):
    """meta.json → 난이도. difficulty가 없으면 base (예전 철). 모르는 값이면 ValueError"""
    d = (meta or {}).get("difficulty") or DEFAULT_DIFFICULTY
    if d not in DIFFICULTIES:
        raise ValueError(f"모르는 난이도 {d!r} (가능: {DIFFICULTIES})")
    return d
