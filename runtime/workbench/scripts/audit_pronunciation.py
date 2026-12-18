#!/usr/bin/env python3
"""Create a non-blocking Chinese pronunciation review index for a series."""

from __future__ import annotations

import argparse
import json
import re
from _opl_file_hash import sha256_file
import yaml
from pathlib import Path
from narration_text_guard import validate_narration_beats

RISK_PATTERNS = {
    "还": "按语境区分 HAI2（仍然/另外）与 HUAN2（归还）",
    "重影": "CHONG2 YING3（重复成影）",
    "重建": "CHONG2 JIAN4（重新建造）",
    "长期": "CHANG2 QI1",
    "生长": "SHENG1 ZHANG3",
    "调节": "TIAO2 JIE2",
    "调整": "TIAO2 ZHENG3",
    "调药": "TIAO2 YAO4",
    "抽血": "CHOU1 XUE4",
    "血钠": "XUE4 NA4",
    "血压": "XUE4 YA1",
    "血糖": "XUE4 TANG2",
    "血脂": "XUE4 ZHI1",
    "贫血": "PIN2 XUE4",
    "出血": "CHU1 XUE4",
    "止血": "ZHI3 XUE4",
    "带血": "DAI4 XUE4",
    "便血": "BIAN4 XUE4",
    "血管": "XUE4 GUAN3",
    "血栓": "XUE4 SHUAN1",
    "非甾体": "FEI1 ZAI1 TI3",
    "甾体": "ZAI1 TI3",
    "细菌": "XI4 JUN1",
    "耐药菌": "NAI4 YAO4 JUN1",
    "链球菌": "LIAN4 QIU2 JUN1",
    "菌群": "JUN1 QUN2",
    "抗菌": "KANG4 JUN1",
    "埃希菌": "AI1 XI1 JUN1",
    "乳酸杆菌": "RU3 SUAN1 GAN3 JUN1",
    "破伤风杆菌": "PO4 SHANG1 FENG1 GAN3 JUN1",
    "致病菌": "ZHI4 BING4 JUN1",
    "杂菌": "ZA2 JUN1",
    "无菌": "WU2 JUN1",
    "菌尿": "JUN1 NIAO4",
    "幽门螺杆菌": "GAN3 JUN1",
    "益生菌": "YI4 SHENG1 JUN1",
    "菌斑": "JUN1 BAN1",
    "铋剂": "BI4 JI4",
    "双相": "SHUANG1 XIANG4",
    "恶心": "E3 XIN1",
    "眩晕": "XUAN4 YUN1",
    "晕厥": "YUN1 JUE2",
    "咽炎": "YAN1 YAN2",
    "吞咽": "TUN1 YAN4",
    "咽痛": "YAN1 TONG4",
    "创伤": "CHUANG1 SHANG1",
    "创面": "CHUANG1 MIAN4",
    "栓塞": "SHUAN1 SE4",
    "梗塞": "GENG3 SE4",
    "鼻塞": "BI2 SE4",
    "动脉": "DONG4 MAI4",
    "静脉": "JING4 MAI4",
    "脉搏": "MAI4 BO2",
    "分泌": "FEN1 MI4",
    "泌尿": "MI4 NIAO4",
    "剂量": "JI4 LIANG4",
    "测量": "CE4 LIANG2",
    "尽量": "JIN3 LIANG4",
    "处理": "CHU3 LI3",
    "处方": "CHU3 FANG1",
    "适应": "SHI4 YING4",
    "反应": "FAN3 YING4",
    "禁忌": "JIN4 JI4",
    "黏膜": "NIAN2 MO2",
    "多年间": "DUO1 NIAN2 JIAN1",
    "应立即": "YING1 LI4 JI2",
    "骨盆": "GU3 PEN2",
    "骨松": "GU3 SONG1",
    "骨质": "GU3 ZHI4",
    "骨骼": "GU3 GE2",
    "耻骨": "CHI3 GU3",
    "便秘": "BIAN4 BI4",
    "处方药": "CHU3 FANG1 YAO4",
    "重度": "ZHONG4 DU4",
    "加重": "JIA1 ZHONG4",
    "冠脉": "GUAN1 MAI4",
    "冠状动脉": "GUAN1 ZHUANG4 DONG4 MAI4",
    "冠心病": "GUAN1 XIN1 BING4",
    "心率": "XIN1 LV4",
    "肺栓塞": "FEI4 SHUAN1 SE4",
    "屏气": "BING3 QI4",
    "屏住呼吸": "BING3 ZHU4 HU1 XI1",
    "咯血": "KA3 XUE4",
    "粘连": "ZHAN1 LIAN2",
    "踝泵": "HUAI2 BENG4",
    "踝关节": "HUAI2 GUAN1 JIE2",
    "腘窝": "GUO2 WO1",
    "尿潴留": "NIAO4 ZHU1 LIU2",
    "会阴": "HUI4 YIN1",
    "枸橼酸": "JU3 YUAN2 SUAN1",
    "焯水": "CHAO1 SHUI3",
    "焯烫": "CHAO1 TANG4",
    "椎间盘": "ZHUI1 JIAN1 PAN2",
    "颈椎": "JING3 ZHUI1",
    "腰椎": "YAO1 ZHUI1",
    "髓核": "SUI3 HE2",
    "纤维环": "XIAN1 WEI2 HUAN2",
    "半月板": "BAN4 YUE4 BAN3",
    "交锁": "JIAO1 SUO3",
    "弹响": "TAN2 XIANG3",
    "正骨": "ZHENG4 GU3",
    "伪影": "WEI3 YING3",
    "造影剂": "ZAO4 YING3 JI4",
    "蛛网膜": "ZHU1 WANG3 MO2",
    "腔隙": "QIANG1 XI4",
    "子囊": "ZI3 NANG2",
    "脑萎缩": "NAO3 WEI3 SUO1",
    "泌乳素": "MI4 RU3 SU4",
    "妊娠": "REN4 SHEN1",
    "痤疮": "CUO2 CHUANG1",
    "瘙痒": "SAO4 YANG3",
    "潜伏": "QIAN2 FU2",
    "假性": "JIA3 XING4",
    "代偿": "DAI4 CHANG2",
    "转氨酶": "ZHUAN3 AN1 MEI2",
}


def load(path: Path):
    return json.loads(path.read_text())


def annotation_spans(value):
    spans = []
    cursor = 0
    last = 0
    for match in re.finditer(r"<([^<>|]+)\|([^<>|]+)>", value):
        cursor += len(value[last:match.start()])
        spans.append({"start": cursor, "end": cursor + len(match[1]), "text": match[1], "pronunciation": match[2]})
        cursor += len(match[1]); last = match.end()
    return spans


TARGET_CHAR = {
    "重影": "重", "重建": "重", "长期": "长", "生长": "长",
    "调节": "调", "调整": "调", "调药": "调", "抽血": "血", "血钠": "血",
    "血压": "血", "血糖": "血", "血脂": "血", "贫血": "血", "出血": "血",
    "止血": "血", "带血": "血", "便血": "血", "血管": "血", "血栓": "血",
    "非甾体": "甾", "甾体": "甾", "细菌": "菌", "耐药菌": "菌", "链球菌": "菌",
    "菌群": "菌", "抗菌": "菌", "埃希菌": "菌", "乳酸杆菌": "菌", "破伤风杆菌": "菌",
    "致病菌": "菌", "杂菌": "菌", "无菌": "菌", "菌尿": "菌",
    "幽门螺杆菌": "菌", "益生菌": "菌", "菌斑": "菌", "铋剂": "铋",
    "双相": "相", "恶心": "恶", "眩晕": "晕",
    "晕厥": "晕", "咽炎": "咽", "吞咽": "咽", "咽痛": "咽", "创伤": "创",
    "创面": "创", "栓塞": "塞", "梗塞": "塞", "鼻塞": "塞", "动脉": "脉",
    "静脉": "脉", "脉搏": "脉", "分泌": "泌", "泌尿": "泌", "剂量": "量",
    "测量": "量", "尽量": "量", "处理": "处", "处方": "处", "适应": "应",
    "反应": "应", "禁忌": "禁", "黏膜": "黏", "多年间": "间", "应立即": "应", "还": "还",
    "骨盆": "骨", "骨松": "骨", "骨质": "骨", "骨骼": "骨", "耻骨": "骨",
    "便秘": "秘", "处方药": "处", "重度": "重", "加重": "重",
    "冠脉": "冠", "冠状动脉": "冠", "冠心病": "冠", "心率": "率",
    "肺栓塞": "塞", "屏气": "屏", "屏住呼吸": "屏", "咯血": "咯",
    "粘连": "粘", "踝泵": "踝", "踝关节": "踝", "腘窝": "腘",
    "尿潴留": "潴", "会阴": "会", "枸橼酸": "枸", "焯水": "焯", "焯烫": "焯",
    "椎间盘": "椎", "颈椎": "椎", "腰椎": "椎", "髓核": "髓", "纤维环": "纤",
    "半月板": "板", "交锁": "锁", "弹响": "弹", "正骨": "骨",
    "伪影": "伪", "造影剂": "造", "蛛网膜": "蛛", "腔隙": "隙", "子囊": "囊", "脑萎缩": "萎",
    "泌乳素": "泌", "妊娠": "娠", "痤疮": "痤", "瘙痒": "瘙",
    "潜伏": "潜", "假性": "假", "代偿": "偿", "转氨酶": "转",
}


def _annotation_conflicts_expected(phrase: str, expected: str, matched_annots: list[dict]) -> str | None:
    """Detect when an explicit <word|PINYIN> uses an unambiguously wrong tone for TARGET_CHAR."""
    exp_tokens = re.findall(r"[A-Z]+[1-5]", expected.upper())
    tchar = TARGET_CHAR.get(phrase)
    if not tchar or not exp_tokens or not matched_annots:
        return None
    if phrase == "还":
        return None
    expected_char_py = exp_tokens[phrase.index(tchar)] if phrase.index(tchar) < len(exp_tokens) else exp_tokens[-1]
    for ann in matched_annots:
        word = ann["text"]
        tokens = ann["pronunciation"].upper().split()
        if tchar not in word or not tokens:
            continue
        idx = word.index(tchar)
        actual_py = tokens[idx] if idx < len(tokens) else tokens[-1]
        if actual_py != expected_char_py:
            return f"{phrase} 标注为 <{word}|{ann['pronunciation']}>，与预期 {expected} 冲突（实际读音为 {actual_py}）"
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workspace", type=Path, required=True)
    selection = ap.add_mutually_exclusive_group(required=True)
    selection.add_argument("--series", help="从workbench.yaml读取精确当前项目；推荐入口")
    selection.add_argument("--episodes", type=Path, help="兼容明确选集JSON；不猜最大版本")
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    root = args.workspace.resolve()
    if args.series:
        config = yaml.safe_load((root / "workbench.yaml").read_text())
        episodes = [{"id": eid, "project": row["project"]} for eid, row in
                    config["series"][args.series]["episodes"].items()]
    else:
        episodes = load(root / args.episodes)
    diagnostics = []
    rows = []
    text_guard_errors = []
    text_guard_warnings = []
    for episode in episodes:
        project = (root / episode["project"]).resolve()
        config_path = project / "project.json"
        config = load(config_path) if config_path.is_file() else {}
        narration_path = project / config.get("narration", "preproduction/narration.json")
        if not narration_path.is_file():
            diagnostics.append({"episode": episode["id"], "code": "narration_missing", "project": str(project)})
            continue
        narration = load(narration_path)
        guard = validate_narration_beats(narration.get("beats", []), normalize=False)
        for err in guard.get("errors", []):
            text_guard_errors.append({"episode": episode["id"], **err})
        for warn in guard.get("warnings", []):
            text_guard_warnings.append({"episode": episode["id"], **warn})
        receipt = project / "audio/narration_beats.json"
        receipt_data = load(receipt) if receipt.is_file() else {}
        by_id = {b["id"]: b for b in receipt_data.get("beats", [])}
        for beat in narration.get("beats", []):
            for phrase, expected in RISK_PATTERNS.items():
                start = 0
                while True:
                    index = beat["text"].find(phrase, start)
                    if index < 0:
                        break
                    ann_spans = annotation_spans(beat.get("tts_text", beat["text"]))
                    matched_ann = [
                        a for a in ann_spans
                        if a["start"] <= index + phrase.index(TARGET_CHAR[phrase]) < a["end"]
                    ]
                    conflict = _annotation_conflicts_expected(phrase, expected, matched_ann)
                    if conflict:
                        diagnostics.append({
                            "episode": episode["id"],
                            "beat": beat["id"],
                            "code": "conflicting_pinyin_annotation",
                            "phrase": phrase,
                            "message": conflict,
                        })
                    audio = by_id.get(beat["id"], {})
                    row_status = "conflict" if conflict else "review_target"
                    rows.append(
                        {
                            "episode": episode["id"],
                            "beat": beat["id"],
                            "phrase": phrase,
                            "context": beat["text"],
                            "expected": expected,
                            "tts_control_present": bool(matched_ann) and not conflict,
                            "requested_annotations": matched_ann,
                            "project": str(project),
                            "narration_sha256": sha256_file(narration_path),
                            "source_offset": index,
                            "model_text": audio.get("model_text"),
                            "audio": audio.get("audio"),
                            "audio_pronunciation_review": (
                                "rejected"
                                if conflict
                                else (
                                    "pending"
                                    if not audio
                                    else (load(Path(audio["audio"]).with_suffix(".json")).get("pronunciation_review", "pending")
                                     if audio.get("audio") and Path(audio["audio"]).with_suffix(".json").is_file()
                                     else "pending")
                                )
                            ),
                            "status": row_status,
                            "note": conflict or "AI/ASR 只定位；实际音频仍需正常速度听辨，ASR同字转写不能证明多音字读音",
                        }
                    )
                    start = index + len(phrase)
    annotated_count = sum(1 for r in rows if r["tts_control_present"])
    out = {
        "schema": "medical_pronunciation_audit/v1",
        "status": "review_index_only",
        "episodes": len(episodes),
        "summary": {
            "total_targets": len(rows),
            "annotated_targets": annotated_count,
            "unannotated_targets": len(rows) - annotated_count,
            "annotation_coverage_ratio": round(annotated_count / max(1, len(rows)), 4) if rows else 1.0,
            "text_guard_errors": len(text_guard_errors),
            "text_guard_warnings": len(text_guard_warnings),
        },
        "targets": rows,
        "text_guard_errors": text_guard_errors,
        "text_guard_warnings": text_guard_warnings,
        "diagnostics": diagnostics,
        "confirmed_errors": [r for r in rows if r["audio_pronunciation_review"] in ("failed", "rejected")
                             or isinstance(r["audio_pronunciation_review"], dict) and
                             r["audio_pronunciation_review"].get("status") in ("failed", "rejected")],
        "method": "语境规则 + 断句/文本门禁 + 可选 ASR 定位；不把规则、ASR、响度或 TTS 输入成功当作发音通过",
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": out["status"], "targets": len(rows), "output": str(args.output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
