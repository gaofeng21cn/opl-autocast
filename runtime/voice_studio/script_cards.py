#!/usr/bin/env python3
"""Standard 4-take (6-10s) phone recording script card generator for 0->1 voice cloning."""
from __future__ import annotations

import re
from typing import Any

_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def _normalize_host_id(host_id: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", str(host_id or "").strip()).strip("_")
    if not cleaned:
        raise ValueError("host_id must be non-empty")
    return cleaned


def _normalize_gender(gender: str | None) -> str:
    g = str(gender or "female").strip().lower()
    if g in ("female", "woman", "f"):
        return "female"
    if g in ("male", "man", "m"):
        return "male"
    raise ValueError(f"Unsupported gender {gender!r}; expected 'female' or 'male'")


def render_script_card_markdown(card: dict[str, Any]) -> str:
    lines: list[str] = [
        f"# 0→1 第 1 代棚级干声试音卡 · {card['display_name']} (`{card['host_id']}`)",
        "",
        f"- **主播标识**：`{card['host_id']}`",
        f"- **显示名称**：{card['display_name']}",
        f"- **嵌入品牌称谓**：{card.get('brand_name') or card['display_name']}",
        f"- **声线性别路由**：`{card['gender']}`",
        "",
        "## 一、手机设备设置清单",
    ]
    for item in card.get("device_checklist") or []:
        lines.append(f"- {item}")
    lines.extend(["", "## 二、安静环境避坑清单"])
    for item in card.get("environment_checklist") or []:
        lines.append(f"- {item}")
    lines.extend(["", "## 三、4 条标准 6–10 秒中文原声录稿（仅需录这 4 条）"])
    for idx, take in enumerate(card.get("takes") or [], start=1):
        dur_lo, dur_hi = take["target_duration_sec"]
        lines.extend([
            f"### {idx}. `{take['slot_id']}` → `{take['filename']}`（{dur_lo:.0f}–{dur_hi:.0f}s · {take['style']}）",
            f"> {take['text']}",
            "",
        ])
    note = str(card.get("multilingual_note") or "").strip()
    if note:
        lines.extend(["## 四、全语种 / 方言 / 人造语自动派生说明", "", note, ""])
    return "\n".join(lines).rstrip() + "\n"


def generate_recording_script_card(
    host_id: str,
    display_name: str,
    *,
    brand_name: str | None = None,
    gender: str = "female",
    include_dialects: bool = True,
) -> dict[str, Any]:
    """Generate structured 4-slot 6-10s Mandarin recording card & markdown guide."""
    hid = _normalize_host_id(host_id)
    dname = str(display_name or "").strip()
    if not dname:
        raise ValueError("display_name must be non-empty")
    bname = str(brand_name).strip() if brand_name is not None and str(brand_name).strip() else None
    persona = bname or dname
    norm_gender = _normalize_gender(gender)

    device_checklist = [
        "iPhone 语音备忘录打开「设置 → 语音备忘录 → 音频质量 → 无损（Lossless）」，关闭通话增强或实时会议降噪。",
        "手机底部麦克风距嘴约 15–20 cm，斜 45° 对准嘴角侧方，避免正对嘴唇产生喷麦爆破音。",
        "每段开读前与读完后各保持 0.5–0.8 秒自然静止，不要边念最后一个字边按停止键。",
        "每段语速自然平稳，控制在 6–10 秒（硬门禁区间 5.0–12.0 秒）；若卡壳直接整条重录，不做句中硬剪。",
    ]
    environment_checklist = [
        "关闭空调、新风、电风扇、空气净化器、加湿器与高转速电脑风扇，确保停顿底噪 <= -63 dBFS（经过去噪后推荐 <= -65 dBFS）。",
        "优先在有窗帘、床品、衣柜或软装书架的小房间录制，避开空旷客厅、走廊或瓷砖墙面混响。",
        "开启手机飞行模式并轻放于软垫或稳定手持，避免手指敲击机壳或桌面共振。",
        "保持日常面对面讲述音量（活跃人声电平 >= -18.0 dBFS，峰值 <= -0.5 dBFS 零削波）。",
    ]
    takes = [
        {
            "slot_index": 1,
            "slot_id": "01_storyteller_brand",
            "filename": f"breeze_{hid}_01_storyteller_brand.wav",
            "style": "温暖叙事开场（Slot 1 主参考声纹与方言胸腔共鸣基底）",
            "target_duration_sec": [6.0, 10.0],
            "embeds_brand": True,
            "text": f"大家好，我是{persona}。今天我们翻开一段尘封已久的真实记录，顺着时间留下的蛛丝马迹，慢慢看清它背后的来龙去脉。",
        },
        {
            "slot_index": 2,
            "slot_id": "02_explainer_clean",
            "filename": f"breeze_{hid}_02_explainer_clean.wav",
            "style": "清晰条理解析（零品牌词纯净机制阐述）",
            "target_duration_sec": [6.0, 10.0],
            "embeds_brand": False,
            "text": "拆开表象看底层结构，真正决定系统走向的往往不是最热闹的那一刻，而是几个看似微小却环环相扣的临界条件。",
        },
        {
            "slot_index": 3,
            "slot_id": "03_standup_brand",
            "filename": f"breeze_{hid}_03_standup_brand.wav",
            "style": "轻快脱口秀节奏（双轮品牌锚定第 1 槽）",
            "target_duration_sec": [6.0, 10.0],
            "embeds_brand": True,
            "text": f"很多人第一次听到这个结论都会愣一下，先别急着下判断，跟着{persona}花两分钟把逻辑理顺，你会发现答案其实特别清晰。",
        },
        {
            "slot_index": 4,
            "slot_id": "04_dialogue_brand",
            "filename": f"breeze_{hid}_04_dialogue_brand.wav",
            "style": "面对面交流收束（双轮品牌锚定第 2 槽）",
            "target_duration_sec": [6.0, 10.0],
            "embeds_brand": True,
            "text": f"如果你也在生活里遇到过类似的困惑，不妨把这一期先记下来，我是{persona}，我们带着证据和好奇心，下一期继续聊。",
        },
    ]

    multilingual_note = (
        "无需额外录制任何外语或方言真声：上述 4 条第 1 代中文棚级干声入库后，"
        "英语将由 Breeze TTS 2 跨语种指令模式自动克隆，粤语通过双槽分离暖引子（voice bootstrap-dialect）自动自举，"
        "日语/法语/西班牙语/阿拉伯语等 30+ 现实外语及辛达语（sjn）/昆雅语（qya）等人造语将通过 PolyglotSeedVC + 声明式音系代理自动迁移至同一主播音色。"
        if include_dialects
        else ""
    )

    card: dict[str, Any] = {
        "schema_version": "opl.voice_script_card.v1",
        "host_id": hid,
        "display_name": dname,
        "brand_name": bname,
        "gender": norm_gender,
        "include_dialects": bool(include_dialects),
        "device_checklist": device_checklist,
        "environment_checklist": environment_checklist,
        "takes": takes,
        "multilingual_note": multilingual_note,
    }
    card["markdown"] = render_script_card_markdown(card)
    return card
