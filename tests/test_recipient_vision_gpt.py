"""#168 수신 GPT 비전 비교 도구(eval/recipient_vision_gpt.py) — 합성만 받는지, 비용 상한, 채택 판정. LLM 호출 없음, 값은 지어낸 것."""
import csv
import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval"))
import recipient_vision_gpt as rg  # noqa: E402

from app import llm  # noqa: E402

VOL = "SYNTH0099T-1995-0001"
PAGE = f"{VOL}-0001"


def _fake(tmp_path, synthetic=True, manifest=True):
    work, bundles = tmp_path / "work", tmp_path / "bundles"
    (work / "platform").mkdir(parents=True)
    (work / "gt").mkdir()
    (work / "ocr_platform" / VOL).mkdir(parents=True)
    (work / "platform" / f"{VOL}.json").write_text(json.dumps([{"doc_id": PAGE, "info": {}}]), encoding="utf-8")
    (work / "ocr_platform" / VOL / f"{PAGE}.json").write_text(
        json.dumps({"lines": ["수 신 가상상사 대표 가나다 담당 과장", "제 목 가상 통보"], "items": []}), encoding="utf-8")
    with (work / "gt" / "review.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["page", "is_start", "recipient"])
        w.writeheader()
        w.writerow({"page": PAGE, "is_start": "Y", "recipient": "가상상사 대표 가나다"})
    if manifest:
        (work / "synth_manifest.json").write_text(json.dumps({"vols": [{"vol": VOL, "form": "table1990"}]}), encoding="utf-8")
    (bundles / VOL).mkdir(parents=True)
    (bundles / VOL / "meta.json").write_text(json.dumps({"vol": VOL, "synthetic": synthetic}), encoding="utf-8")
    import cv2
    cv2.imwrite(str(bundles / VOL / f"{PAGE}.jpg"), np.full((350, 246, 3), 255, np.uint8))
    return ["--work", str(work), "--bundles", str(bundles), "--out", str(tmp_path / "out")]


def test_rejects_real_data_paths(tmp_path):
    for flag, bad in (("--work", tmp_path / "aihub_extracted" / "88"), ("--bundles", tmp_path / "records_poc" / "work")):
        args = ["--work", str(tmp_path / "w"), "--bundles", str(tmp_path / "b"), "--out", str(tmp_path / "o")]
        args[args.index(flag) + 1] = str(bad)
        with pytest.raises(SystemExit, match="실제 자료"):
            rg.main(args)


def test_rejects_non_synthetic(tmp_path):
    with pytest.raises(SystemExit, match="합성"):
        rg.main(_fake(tmp_path, synthetic=False) + ["--dry-run"])


def test_rejects_vol_missing_from_manifest(tmp_path):
    with pytest.raises(SystemExit, match="합성 철이 아닌"):
        rg.main(_fake(tmp_path, manifest=False) + ["--dry-run"])


def test_out_outside_repo(tmp_path):
    args = _fake(tmp_path)
    args[args.index("--out") + 1] = str(ROOT / "tmp_rg")
    with pytest.raises(SystemExit, match="저장소 밖"):
        rg.main(args + ["--dry-run"])


def test_dry_run_estimate_and_cap(tmp_path, monkeypatch, capsys):
    """상한 추정: 텍스트 + 이미지(IMAGE_TOKENS) 두 호출. 상한을 넘으면 키를 읽기 전에 종료 코드 2"""
    monkeypatch.setattr(rg.fv, "openai_key", lambda: pytest.fail("dry-run·상한 초과는 키를 읽지 않는다"))
    args = _fake(tmp_path)
    assert rg.main(args + ["--dry-run"]) == 0
    assert "호출 2" in capsys.readouterr().out
    assert rg.main(args + ["--max-usd", "0.0001"]) == 2


def test_messages_text_is_production_and_image_adds_picture(tmp_path):
    args = _fake(tmp_path)
    work, bundles = Path(args[1]), Path(args[3])
    (vol, p, d, doc, img, g), = rg.targets(work, bundles, [VOL])
    text = rg.messages("text", d, doc, img)
    prod = llm.extract_messages(rg.SCHEMA, d["lines"])
    assert text[0] == prod[0]
    image = rg.messages("image", d, doc, img)
    assert image[0]["content"].startswith(prod[0]["content"]) and rg.rv.IMAGE_NOTE in image[0]["content"]
    assert image[1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert rg.call_estimate("gpt-4.1-mini", image, "image") > rg.call_estimate("gpt-4.1-mini", text, "text")


def _rows(text_ok, image_ok, text_usd, image_usd):
    rows = []
    for v, oks, usd in (("text", text_ok, text_usd), ("image", image_ok, image_usd)):
        rows += [{"variant": v, "ok_raw": o, "ok_fixed": o, "usd": usd, "use": {"in": 1}} for o in oks]
    return rows


def test_decide_rule_fixed_before_measuring():
    """채택 = 보정 후 수신 정답률 +10%p 이상 AND 건당 비용 2배 이하 (2026-12-03 사용자 결정)"""
    n = 20
    s = rg.summarize(_rows([True] * 10 + [False] * 10, [True] * 12 + [False] * 8, 0.001, 0.0019))
    assert rg.decide(s) == {"decided": True, "gain_pp": 10.0, "cost_ratio": 1.9, "adopt": True}
    s = rg.summarize(_rows([True] * 10 + [False] * 10, [True] * 11 + [False] * 9, 0.001, 0.0015))
    assert rg.decide(s)["adopt"] is False  # +5%p
    s = rg.summarize(_rows([True] * 10 + [False] * 10, [True] * 20, 0.001, 0.0021))
    assert rg.decide(s)["adopt"] is False  # 2.1배
    s = rg.summarize(_rows([True] * n, [True] * (n - 1), 0.001, 0.001))
    assert rg.decide(s)["decided"] is False  # 짝이 안 맞으면 판정하지 않는다
