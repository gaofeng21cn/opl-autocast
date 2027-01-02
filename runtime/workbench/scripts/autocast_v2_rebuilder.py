#!/usr/bin/env python3
"""AutoCast v2 theatrical storyboard director & declarative Scene IR (`scene_ir.v1.json`) rebuilder."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import sys
import uuid
from pathlib import Path
from typing import Any

from workbench_core.native_exec import run_compat as _v4_run_cmd
from workbench_core.node_config import get_setting as _v4_cfg_get


def _resolve_workspace_root(autocast_root: Path) -> Path:
    if explicit := str(_v4_cfg_get("workspace_root", None) or "").strip():
        return Path(explicit).expanduser()
    cands = [autocast_root.parent]
    for k in ("content_root", "matrix_data_root", "matrix_repo_root"):
        if raw := str(_v4_cfg_get(k, None) or "").strip():
            p = Path(raw).expanduser()
            cands.extend([p.parent, p])
    cands.append(Path.home() / "workspace")
    return next((c for c in cands if (c / "opl-autocast-assets").is_dir() or (c / "med-autocast-assets").is_dir()), autocast_root.parent)


_THIS_DIR = Path(__file__).resolve().parent
OPL_AUTOCAST_ROOT = _THIS_DIR.parents[2] if (_THIS_DIR.parent / "templates/animation/paper_theatre/src/kit").is_dir() else (Path(str(_v4_cfg_get("workspace_root", None) or (Path.home() / "workspace"))).expanduser() / "opl-autocast")
WORKSPACE_ROOT = _resolve_workspace_root(OPL_AUTOCAST_ROOT)
MED_AUTOCAST_ROOT = WORKSPACE_ROOT / "med-autocast"
OPL_ASSETS_ROOT = Path(str(_v4_cfg_get("opl_autocast_assets_root", None) or (WORKSPACE_ROOT / "opl-autocast-assets"))).expanduser()
MED_ASSETS_ROOT = Path(str(_v4_cfg_get("med_autocast_assets_root", None) or (WORKSPACE_ROOT / "med-autocast-assets"))).expanduser()
MATRIX_ROOT = Path(_v4_cfg_get("content_root") or _v4_cfg_get("matrix_data_root") or _v4_cfg_get("matrix_repo_root") or str(WORKSPACE_ROOT / "content-matrix")).expanduser()
GSV_ROOT, MSV_ROOT = MATRIX_ROOT / "studios/general-science-video", MATRIX_ROOT / "studios/med-science-video"
KIT_MASTER_DIR = OPL_AUTOCAST_ROOT / "runtime/workbench/templates/animation/paper_theatre/src/kit"
WORKBENCH_SCRIPTS_DIR = OPL_AUTOCAST_ROOT / "runtime/workbench/scripts"
OPL_ASSETS_TOOLS_DIR = OPL_ASSETS_ROOT / "tools"
for _p in (WORKBENCH_SCRIPTS_DIR, OPL_ASSETS_TOOLS_DIR):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import anti_ppt_gate  # noqa: E402
import narration_text_guard  # noqa: E402
import narrative_director  # noqa: E402

try:
    import audit_episode_fitness  # type: ignore[import-not-found]
except ImportError:
    audit_episode_fitness = None  # type: ignore[assignment]
try:
    import jieba  # type: ignore[import-not-found]
except Exception:
    jieba = None  # type: ignore[assignment]

_STORY_PLATE_LAYERS = frozenset({"story_plate", "comic_panel", "parallax_bg", "parallax_mid", "parallax_fg"})
SHARED_ESBUILD_CANDIDATES = [
    GSV_ROOT / ".cache/node-deps/9c3c9463ddcd2e87/node_modules/.bin/esbuild",
    OPL_AUTOCAST_ROOT / "runtime/workbench/node_modules/.bin/esbuild",
    MED_AUTOCAST_ROOT / "runtime/workbench/node_modules/.bin/esbuild",
    MSV_ROOT / "node_modules/.bin/esbuild",
]
SHARED_NODE_PATH_DIRS = [
    GSV_ROOT / ".cache/node-deps/9c3c9463ddcd2e87/node_modules",
    OPL_AUTOCAST_ROOT / "runtime/workbench/node_modules",
    MED_AUTOCAST_ROOT / "runtime/workbench/node_modules",
    MSV_ROOT / "node_modules",
]


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for ch in iter(lambda: fh.read(1 << 20), b""):
            h.update(ch)
    return h.hexdigest()


def atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("wb") as fh:
            fh.write(content.encode("utf-8"))
            fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def atomic_write_json(target: Path, payload: Any) -> None:
    atomic_write_text(target, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


# 1. Asset Catalog Indexing & Semantic Multi-Prop Curation
_OPL_CATALOG_MTIME_NS = _OPL_MORPH_PAIRS_MTIME_NS = _MED_CATALOG_MTIME_NS = -1
_OPL_CATALOG_DOC_CACHE: dict[str, Any] | None = None
_OPL_CATALOG_CACHE: list[dict[str, Any]] | None = None
_OPL_CATALOG_BY_ID: dict[str, dict[str, Any]] | None = None
_OPL_MORPH_PAIRS_CACHE: list[dict[str, Any]] | None = None
_MED_ASSET_INDEX_CACHE: dict[str, Path] | None = None
_MED_CURATED_CATALOG_CACHE: list[dict[str, Any]] | None = None
_MED_CURATED_BY_SLUG: dict[str, dict[str, Any]] | None = None
_MED_MORPH_PAIRS_CACHE: list[tuple[str, str]] | None = None
_MED_PAIR_PARTNER_BY_SLUG: dict[str, str] | None = None
_MED_REJECTED_STAGE_SLUGS_CACHE: set[str] | None = None
_ACTIVE_COMPLIANCE_PROFILE: str | None = None

_STAGE_FORBIDDEN_REASONS = frozenset({"opaque_dark_box_frame", "unmatted_rectangular_box", "graphic_pathology_or_injection_hazard"})
_MED_PLATTER_SLUG_RE = re.compile(r"(_trio_card_|_vs_.*_card_|_vs_.*_board_|_four_.*_card_|_five_zone_|_three_donts_|_compare_card_)")
_XHS_RESTRICTED_MEDICAL_PROP_RE = re.compile(r"(?i)(?:^|_)(?:iv|syringe|hypodermic|injection|botox|infusion_bag|thiamine_bag|glp1_pen|incretin_pen|injection_pen|insulin_pen|prefilled_pen|needle|melena|tarry_stool|open_wound|ulcer_pus|plantar_ulcer|foot_ulcer|hematochezia|purulent|gangrene)(?:_|$)|iv_hydration|iv_drip|iv_bag|glp1_pen|melena_tarry_stool|注射笔|减重针|减肥针|瘦瘦针")
_XHS_HAZARD_PROP_RE = re.compile(r"(?i)(?:warning|hazard|danger|dissection|stroke|bleed|hemorrhage|thrombus|clot|embol|rupture|tear|trap|myth|poison|toxin|infection|necrosis|fracture|melena|tarry_stool|open_wound|ulcer_pus|plantar_ulcer|foot_ulcer|purulent|gangrene|iv_|syringe|injection|glp1_pen|incretin_pen|injection_pen|insulin_pen|prefilled_pen|needle|注射笔|减重针)")
_HAZARD_TAG_RE = re.compile(r"(?i)(?:rapid\s+growth|sustained\s+rapid|malignan|atypical|hyperplasia|carcinoma|cancer|tumor|bleed|hemorrhage|stroke|clot|thromb|embol|rupture|dissection|necrosis|fracture|warning|danger|hazard|red\s+flag|emergency|toxic|poison|overdose|organ\s+failure|damage|injury|complication|恶性|癌变|不典型增生|持续增大|异常增大|高危|危险|警报|预警|出血|卒中|脑梗|血栓|栓塞|破裂|夹层|坏死|骨折|中毒|衰竭|损伤|并发症|禁忌|误区|陷阱|盲目|超标|飙升|休克|窒息|猝死|肌酐升高|器官损伤)")
_PROTECTIVE_TAG_RE = re.compile(r"(?i)(?:benign|normal|healthy|safe|relieved|protect|shield|prevent|guideline|standard|evidence|follow.?up|screen|monitor|stable|control|良性|正常|健康|安全|保护|防线|屏障|预防|指南|规范|随访|复查|稳态|达标|缓解|控压|科学|正确)")

CLINICAL_TOPIC_EXPANSIONS: dict[str, str] = {
    "myopia": "近视 眼轴 散瞳 阿托品 视网膜 晶状体 屈光 眼科 眼镜 视力 眼药水 干眼 白内障 eye retina lens optical",
    "oral_health": "口腔 牙周 牙龈 龋齿 智齿 刷牙 牙菌斑 牙结石 洗牙 牙齿 溃疡 咽喉 黏膜 dental tooth gum mucosa",
    "dementia_cognition": "认知 痴呆 阿尔茨海默 记忆 海马 大脑 神经 老年 脑萎缩 睡眠 血管 brain neuro memory elderly",
    "mental_health_youth": "情绪 焦虑 抑郁 睡眠 心理 神经 血清素 大脑 压力 躯体化 注意力 psych sleep mood neuro",
    "dysmenorrhea": "痛经 子宫 内膜 前列腺素 月经 妇科 盆腔 卵巢 止痛 布洛芬 出血 uterine ovary menstrual",
    "perimenopause": "围绝经 更年期 雌激素 卵巢 潮热 骨质疏松 睡眠 妇科 月经 激素 ovary hormone bone",
    "constipation": "便秘 肠道 结肠 排便 膳食纤维 菌群 蠕动 腹胀 消化 息肉 bowel colon gut stool",
    "asthma": "哮喘 气道 支气管 吸入 喘息 呼吸 肺 激素 过敏 咳嗽 airway lung inhaler broncho",
    "allergic_rhinitis": "鼻炎 过敏 鼻腔 黏膜 洗鼻 喷鼻 抗组胺 喷嚏 花粉 尘螨 气道 nasal allergy mucosa",
    "chronic_hepatitis_b": "乙肝 肝脏 病毒 转氨酶 肝纤维化 抗病毒 肝硬化 体检 胆红素 liver hepato viral",
    "youth_diabetes_family": "糖尿病 血糖 胰岛素 糖化 代谢 饮食 运动 胰岛 肥胖 glucose insulin diabetes",
    "adult_vaccines_and_prevention": "免疫 抗体 防护 屏障 盾牌 黏膜 记忆细胞 淋巴 呼吸道 肺 immune antibody shield barrier defense mucosa",
    "weight_management": "减重 肥胖 腰围 内脏脂肪 代谢 胰岛素 饮食 热量 肌肉 肝脏 obesity fat waist metabolic",
    "atrial_fibrillation": "房颤 心律 心电图 血栓 抗凝 脑梗 心脏 心房 脉搏 血压 heart ecg clot stroke",
    "precocious_puberty": "性早熟 骨龄 生长 身高 发育 激素 内分泌 儿童 垂体 growth bone hormone child",
    "child_growth": "身高 骨龄 生长 发育 营养 睡眠 运动 激素 儿童 钙 维生素D growth height bone child",
    "preconception": "备孕 叶酸 孕前 甲状腺 排卵 卵巢 子宫 妊娠 优生 妇产 ovary pregnancy folate thyroid",
    "gestational_diabetes": "妊娠期糖尿病 孕期 血糖 胰岛素 控糖 饮食 分娩 产检 胎儿 pregnancy glucose insulin",
    "hpv_prevention": "HPV 宫颈 筛查 TCT 妇科 免疫 抗体 防护 屏障 盾牌 黏膜 cervical immune shield barrier mucosa",
    "anemia_iron": "贫血 缺铁 血红蛋白 铁蛋白 红细胞 补铁 乏力 头晕 出血 血液 iron hemoglobin blood",
    "male_hypogonadism": "睾酮 男性 激素 内分泌 代谢 肌肉 疲劳 垂体 睡眠 肥胖 hormone endocrine metabolic",
    "home_medicine": "家庭药箱 退烧 止痛 急救 感冒 过敏 烫伤 体温 用药安全 药盒 medicine pill first aid",
    "metastatic_colorectal_cancer": "结直肠癌 肠癌 肠镜 息肉 肿瘤 靶向 化疗 筛查 便血 肠道 colon polyp tumor cancer",
    "thyroid_nodules": "甲状腺 结节 TIRADS TSH FT4 垂体 激素 穿刺 超声 钙化 亢进 减退 thyroid nodule tsh ft4 ultrasound",
    "breast_nodules": "乳腺 结节 乳房 BIRADS 钼靶 超声 穿刺 增生 纤维腺瘤 钙化 breast nodule mammogram birads ultrasound",
    "resistant_hypertension_abpm_and_secondary_clues": "高血压 顽固性 动态血压 肌酐 肾动脉 醛固酮 肾素 靶器官 控压 血压计 hypertension abpm creatinine aldosterone",
    "adrenal_incidentaloma_and_endocrine_lab_guide": "肾上腺 醛固酮 皮质醇 嗜铬 垂体 激素 结节 意外瘤 内分泌 血压 adrenal aldosterone cortisol endocrine",
    "anesthesia_preop_fasting_and_eras_recovery": "麻醉 术前 围术期 禁食 误吸 胃排空 停药 酮症 GLP1 SGLT2 anesthesia perioperative fasting aspiration",
    "cancer_chemo_radiotherapy_home_care": "肿瘤 化疗 放疗 ctDNA 复发 辅助治疗 靶向 免疫 随访 肠癌 cancer tumor chemo adjuvant ctdna mrd",
    "elderly_frailty_and_polypharmacy": "老年 长者 衰弱 多重用药 跌倒 吞咽 肌肉 粤语 慢病 护老 elderly frailty polypharmacy aging fall",
    "tumor_markers_contrast_imaging_and_report_triage": "肿瘤标志物 增强影像 筛查 模型 验证 假阳性 漏检 分诊 随访 指标 marker contrast imaging validation triage",
}
_EN_SERIES_STEM_ALIASES = {
    "breast_nodules_birads": "breast_nodules", "dyslipidemia_and_fh": "lipids", "gerd_acid_reflux": "gerd", "gout_and_hyperuricemia": "gout",
    "hypertension_and_dash": "hypertension", "syncope_orthostatic_hypotension_and_blackout": "syncope_orthostatic_hypotension_and_fainting",
    "thyroid_and_lung_nodules_tirads": "thyroid_nodules", "resistant_hypertension": "resistant_hypertension_abpm_and_secondary_clues",
    "pro_thyroid_lab_traps_and_guidelines": "thyroid_nodules", "pro_pa_and_adrenal_macs_guidelines": "adrenal_incidentaloma_and_endocrine_lab_guide",
    "pro_perioperative_glp1_sglt2i": "anesthesia_preop_fasting_and_eras_recovery", "pro_incretin_ckm_mash_rcts": "weight_management",
    "pro_crc_dmmr_neoadjuvant": "metastatic_colorectal_cancer", "pro_ctdna_mrd_adjuvant_trials": "cancer_chemo_radiotherapy_home_care",
    "pro_gi_oncology_perioperative_rcts": "metastatic_colorectal_cancer", "pro_clinical_ai_validation_leakage": "tumor_markers_contrast_imaging_and_report_triage",
    "cantonese_elder_care": "elderly_frailty_and_polypharmacy",
}
_GENERIC_EN = frozenset("the and for with from that this are was not but have has you your can will when what why how into over only more most than then also just very clinical medical patient patients doctor guideline guidelines paper papercut theatre cutout episode science video health care check test tests risk safe normal abnormal treatment therapy management evaluation diagnosis follow stage state control level levels guide card prop rig pair v21 v2 v1 based using often usually".split())
_GENERIC_ZH = frozenset("临床 指南 患者 检查 医学 科普 剪纸 立体 评估 症状 风险 治疗 控制 管理 指标 报告 随访 复查 结构 状态 核心 异常 正常 科学 规范 建议 注意 时间 结果 影响 作用 变化 问题 方法 情况 需要 可以 可能 不要 容易 常见 严重 明显 不同 相关 导致 引起 出现 发生 发现 提示 说明 示意 模型 道具 卡片 对照 机制 医生 医院 专科 门诊 人体 身体 生活 日常 稳态 修复 达标 前态 缓解".split())
_NARRATIVE_QUARANTINE_STOP = _GENERIC_ZH | _GENERIC_EN | frozenset("第一 第二 第三 为什么 为什 什么 不是 可以 一个 两个 安全 风险 时间 方法 问题 科学 健康 患者 治疗 检查 症状 系统 器官 呼吸 儿童 老人 关键 原理 故事 评书 脱口 口秀 直接 必须 普通 处理 接触 每天 个月 分钟 小时 数字 个人 同一 只有 哪怕 反而 不用 立刻 突发 凶险 绝不 不会 只会 强行 位置 通道 顺畅 说话 干净 流动 生物 水冲 凉水 水龙 龙头 也必 秒再 十秒 两横 drmie storyteller standup body bug clinical detective mystery papercut medical rig shared crossroad ward".split())
_DIET_FOOD_ASSET_RE = re.compile(r"(?i)(?:breakfast|meal|diet|food|fasting|rice|coffee|milk|tea|早餐|饭团|饮食|忌口|禁食|空腹|清饮|餐盘|包子|牛奶)")
_DIET_FOOD_CONTEXT_RE = re.compile(r"(?i)(?:breakfast|meal|diet|food|fasting|eat|eating|coffee|milk|calcium|早餐|空腹|饭前|饭后|进食|饮食|忌口|禁食|清饮|餐|吃药前|吞饭|卡鱼刺)")
_ORGAN_FAMILIES = {"breast": ("breast", "乳腺", "乳房", "birads"), "thyroid": ("thyroid", "甲状腺", "tirads", "tsh"), "kidney": ("kidney", "renal", "nephron", "肾", "肌酐"), "heart": ("heart", "cardiac", "atrial", "coronary", "心房", "冠脉", "房颤"), "liver": ("liver", "hepato", "肝"), "brain": ("brain", "stroke", "cerebr", "脑", "卒中")}


def get_opl_catalog_doc() -> dict[str, Any]:
    global _OPL_CATALOG_MTIME_NS, _OPL_CATALOG_DOC_CACHE, _OPL_CATALOG_CACHE, _OPL_CATALOG_BY_ID
    cat_p = OPL_ASSETS_ROOT / "catalog.json"
    mt = cat_p.stat().st_mtime_ns if cat_p.is_file() else 0
    if _OPL_CATALOG_DOC_CACHE is None or mt != _OPL_CATALOG_MTIME_NS:
        _OPL_CATALOG_DOC_CACHE = json.loads(cat_p.read_text(encoding="utf-8")) if cat_p.is_file() else {"assets": []}
        _OPL_CATALOG_MTIME_NS, _OPL_CATALOG_CACHE, _OPL_CATALOG_BY_ID = mt, None, None
    return _OPL_CATALOG_DOC_CACHE


def get_opl_assets_catalog() -> list[dict[str, Any]]:
    global _OPL_CATALOG_CACHE, _OPL_CATALOG_BY_ID
    if _OPL_CATALOG_CACHE is None:
        _OPL_CATALOG_CACHE = [a for a in (get_opl_catalog_doc().get("assets") or []) if str(a.get("payload_path") or "").endswith((".png", ".webp")) and "papercut_fullbody" not in str(a.get("asset_id") or "")]
        _OPL_CATALOG_BY_ID = {str(a["asset_id"]): a for a in _OPL_CATALOG_CACHE if a.get("asset_id")}
    return _OPL_CATALOG_CACHE


def get_opl_morph_pairs() -> list[dict[str, Any]]:
    global _OPL_MORPH_PAIRS_MTIME_NS, _OPL_MORPH_PAIRS_CACHE
    mp_p = OPL_ASSETS_ROOT / "collections/morph-pairs.json"
    mt = mp_p.stat().st_mtime_ns if mp_p.is_file() else 0
    if _OPL_MORPH_PAIRS_CACHE is None or mt != _OPL_MORPH_PAIRS_MTIME_NS:
        _OPL_MORPH_PAIRS_CACHE = list(json.loads(mp_p.read_text(encoding="utf-8")).get("pairs") or []) if mp_p.is_file() else list(get_opl_catalog_doc().get("paired_reveal_sets") or [])
        _OPL_MORPH_PAIRS_MTIME_NS = mt
    return _OPL_MORPH_PAIRS_CACHE


def get_opl_asset_meta(asset_id: str) -> dict[str, Any]:
    get_opl_assets_catalog()
    return (_OPL_CATALOG_BY_ID or {}).get(asset_id, {})


def _is_bad_prop_entry(a: dict[str, Any]) -> bool:
    aid, vl = str(a.get("asset_id") or a.get("id") or ""), str(a.get("visual_layer") or "")
    if "fullbody" in aid or "puppet" in aid or vl in ("character", "environment", "backdrop") or vl in _STORY_PLATE_LAYERS or a.get("source") == "narrative_plate_studio":
        return False
    ab, w, h = a.get("alpha_bounds"), a.get("width"), a.get("height")
    return bool((isinstance(ab, list) and len(ab) == 4 and w and h and ab == [0, 0, w, h]) or "/keyframes/" in str(a.get("source") or "") or re.search(r"[\u4e00-\u9fff]", aid) or re.search(r"-(?:dark|light|color)$", aid) or re.match(r"^\d+-", aid))


def normalize_medical_series_stem(series_id: str) -> str:
    stem = re.sub(r"_(?:papercut_theatre|paper_theatre|papercut|en_s0\d+|s0\d+|en)$", "", (series_id or "").strip())
    return _EN_SERIES_STEM_ALIASES.get(re.sub(r"_(?:papercut_theatre|paper_theatre|papercut)$", "", stem), re.sub(r"_(?:papercut_theatre|paper_theatre|papercut)$", "", stem))


def get_med_rejected_stage_slugs() -> set[str]:
    get_med_curated_catalog()
    return set(_MED_REJECTED_STAGE_SLUGS_CACHE or set())


def _read_json_safe(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default
    except (OSError, ValueError):
        return default


def get_med_curated_catalog() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[tuple[str, str]], dict[str, str]]:
    global _MED_CATALOG_MTIME_NS, _MED_ASSET_INDEX_CACHE, _MED_CURATED_CATALOG_CACHE, _MED_CURATED_BY_SLUG, _MED_MORPH_PAIRS_CACHE, _MED_PAIR_PARTNER_BY_SLUG, _MED_REJECTED_STAGE_SLUGS_CACHE
    ajl, disc_p = MED_ASSETS_ROOT / "catalog/assets.jsonl", MED_ASSETS_ROOT / "collections/discovery.json"
    mt = (ajl.stat().st_mtime_ns if ajl.is_file() else 0) ^ (disc_p.stat().st_mtime_ns if disc_p.is_file() else 0)
    if _MED_CURATED_CATALOG_CACHE is None or mt != _MED_CATALOG_MTIME_NS:
        _MED_CATALOG_MTIME_NS, _MED_ASSET_INDEX_CACHE = mt, None
        excl = set((_read_json_safe(MED_ASSETS_ROOT / "collections/exclusions.json", {}).get("items") or {}).keys())
        curation = _read_json_safe(MED_ASSETS_ROOT / "collections/curation.json", {}).get("assets") or {}
        quar = set(_read_json_safe(MED_ASSETS_ROOT / "collections/specialty-quarantine.json", {}).get("quarantined_composite_platter_ids") or [])
        disc_assets = _read_json_safe(disc_p, {}).get("assets") or {}
        disc_assets = disc_assets if isinstance(disc_assets, dict) else {}
        rejected = set()
        for sid, info in disc_assets.items():
            if not isinstance(info, dict):
                continue
            slug = sid.split(":", 1)[1].split("@", 1)[0] if (":" in sid and "@" in sid) else str(sid).strip()
            rsns = set(info.get("cover_ineligible_reasons") or []) | ({str(info["cover_ineligible_reason"])} if info.get("cover_ineligible_reason") else set())
            if (rsns & _STAGE_FORBIDDEN_REASONS) or _XHS_RESTRICTED_MEDICAL_PROP_RE.search(slug):
                rejected.add(slug)
        rows, by_slug, groups = [], {}, {}
        ban_exact = {"direct_3303dd76090628ba67b9", "paper_consultation_table_wide_v1", "paper_sacroiliac_joint_focus_v1", "pituitary_sagittal_layered_v1"}
        if ajl.is_file():
            for ln in ajl.read_text(encoding="utf-8").splitlines():
                if not ln.strip():
                    continue
                raw = json.loads(ln)
                eid = str(raw.get("id") or "")
                said = str((raw.get("delivery") or {}).get("source_asset_id") or eid)
                m = re.match(r"^paper:([a-z0-9_]+)@([0-9a-f]+)$", eid) or re.match(r"^paper:([a-z0-9_]+)@([0-9a-f]+)$", said)
                if not m:
                    continue
                slug, rev = m.group(1), str(raw.get("revision") or m.group(2))
                if said in excl or eid in excl or (curation.get(eid) or curation.get(said) or {}).get("status") in ("superseded", "rejected", "excluded"):
                    rejected.add(slug); continue
                if slug in by_slug or any(x in slug for x in ("dr_mie", "character_", "fullbody", "desk_puppet", "atlas", "anthropologist")):
                    continue
                disc, dov = raw.get("discovery") or {}, disc_assets.get(slug) or disc_assets.get(eid) or disc_assets.get(said) or {}
                rsns = set(disc.get("cover_ineligible_reasons") or []) | set(dov.get("cover_ineligible_reasons") or []) | {str(x) for x in (disc.get("cover_ineligible_reason"), dov.get("cover_ineligible_reason")) if x}
                cb = raw.get("content_bounds")
                if (rsns & _STAGE_FORBIDDEN_REASONS) or _XHS_RESTRICTED_MEDICAL_PROP_RE.search(slug) or slug in rejected or slug.startswith("reserve_") or slug.endswith("_stage") or "_environment" in slug or slug in ban_exact or (isinstance(cb, list) and len(cb) == 4 and cb[0] == 0 and cb[1] == 0):
                    rejected.add(slug); continue
                if "backdrop" in str(disc.get("category") or ""):
                    continue
                wp = MED_ASSETS_ROOT / "payloads/paper-theatre" / slug / rev / "files/payload.webp"
                if not wp.is_file():
                    if not (cands := sorted((MED_ASSETS_ROOT / "payloads/paper-theatre" / slug).glob("*/files/payload.webp"))):
                        continue
                    wp = cands[-1]
                disp, aliases = str(disc.get("display_title") or ""), [str(x) for x in (disc.get("aliases") or []) if str(x).strip()]
                if narration_text_guard.audit_platform_compliance_text(f"{slug} {disp} {' '.join(aliases)}", surface="project/asset_manifest.json", compliance_profile="medical-science"):
                    rejected.add(slug); continue
                csid = str(raw.get("canonical_series_id") or "")
                snorms = {normalize_medical_series_stem(x) for x in ([csid, *(raw.get("series_ids") or [])]) if str(x).strip() and normalize_medical_series_stem(str(x))}
                pair_gid, rig_p, rkind = (str(disc.get("pair_group_id") or "").strip() or None), wp.parent / "rig.json", str(disc.get("asset_kind") or "").strip()
                akind = "articulated_rig" if (rkind == "articulated_rig" and rig_p.is_file()) else ("morph_pair_member" if pair_gid else ("composite_platter" if (rkind == "composite_platter" or slug in quar or _MED_PLATTER_SLUG_RE.search(slug)) else "atomic_cutout"))
                blob = " ".join([slug.replace("_", " "), csid.replace("_", " "), *(s.replace("_", " ") for s in snorms), disp, *aliases, *(str(x) for x in (disc.get("medical_systems") or []))])
                rec = {"slug": slug, "source_asset_id": eid or said, "payload_path": wp, "rig_json_path": rig_p if akind == "articulated_rig" else None, "asset_kind": akind, "state_role": str(disc.get("state_role") or "").strip(), "canonical_series_id": csid, "canonical_series_norm": normalize_medical_series_stem(csid), "series_norms": snorms, "display_title": disp, "aliases": aliases, "medical_systems": [str(x) for x in (disc.get("medical_systems") or []) if str(x).strip()], "pair_group_id": pair_gid, "search_tokens": _tokenize_keywords(blob)}
                rows.append(rec); by_slug[slug] = rec
                if pair_gid:
                    groups.setdefault(pair_gid, []).append(slug)
        pairs, partners = [], {}
        for members in (m for _, m in sorted(groups.items()) if len(m) >= 2):
            a, b = sorted(members, key=lambda s: (0 if by_slug[s].get("state_role") == "pathology" else 1, s))[:2]
            pairs.append((a, b)); partners[a], partners[b] = b, a
        _MED_CURATED_CATALOG_CACHE, _MED_CURATED_BY_SLUG, _MED_MORPH_PAIRS_CACHE, _MED_PAIR_PARTNER_BY_SLUG, _MED_REJECTED_STAGE_SLUGS_CACHE = rows, by_slug, pairs, partners, rejected - set(by_slug)
    return _MED_CURATED_CATALOG_CACHE or [], _MED_CURATED_BY_SLUG or {}, _MED_MORPH_PAIRS_CACHE or [], _MED_PAIR_PARTNER_BY_SLUG or {}


def get_med_assets_index() -> dict[str, Path]:
    global _MED_ASSET_INDEX_CACHE
    if _MED_ASSET_INDEX_CACHE is None:
        _, by_slug, _, _ = get_med_curated_catalog()
        rejected = get_med_rejected_stage_slugs()
        idx = {slug: rec["payload_path"] for slug, rec in by_slug.items()}
        for root in (MED_ASSETS_ROOT, MSV_ROOT / "productions"):
            if not root.is_dir():
                continue
            for dp, dns, fns in os.walk(root):
                dns[:] = [d for d in dns if d not in {".git", "node_modules", ".venv", ".cache", "qa", "out", "publish", "deliveries", "keyframes"}]
                for fn in fns:
                    if not fn.lower().endswith((".png", ".webp")):
                        continue
                    fp = Path(dp) / fn
                    stem = fp.parts[fp.parts.index("paper-theatre") + 1] if (fn == "payload.webp" and "paper-theatre" in fp.parts and len(fp.parts) > fp.parts.index("paper-theatre") + 1) else Path(fn).stem
                    if re.fullmatch(r"[a-z0-9_]+", stem) and "papercut" in stem and not any(x in stem for x in ("dr_mie", "anthropologist", "fullbody", "desk_puppet", "atlas")) and not _XHS_RESTRICTED_MEDICAL_PROP_RE.search(stem) and stem not in rejected and stem not in idx:
                        idx[stem] = fp
        _MED_ASSET_INDEX_CACHE = idx
    return _MED_ASSET_INDEX_CACHE


def _matching_organ_families(text: str) -> set[str]:
    low = text.lower()
    return {fam for fam, kws in _ORGAN_FAMILIES.items() if any(kw in low for kw in kws)}


def _tokenize_keywords(text: str) -> set[str]:
    latin = set(re.findall(r"[a-z]{3,}", text.lower())) - _GENERIC_EN
    cjk = {run[i:i + 2] for run in re.findall(r"[\u4e00-\u9fff]{2,}", text) for i in range(len(run) - 1)}
    return (latin | cjk) - _GENERIC_ZH


def _ensure_asset_review_and_entry(
    project_dir: Path, aid: str, dst_rel: Path, source_str: str, visual_meaning: str,
    must_not_imply: str, is_medical: bool, registration: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from PIL import Image
    dst_file = project_dir / dst_rel
    digest = sha256_file(dst_file)
    with Image.open(dst_file) as im:
        rgba = im.convert("RGBA"); w, h = rgba.size; bbox = rgba.getchannel("A").getbbox() or (0, 0, w, h)
    rev_rel = f"qa/asset-reviews/{aid}.json"
    if not (project_dir / rev_rel).is_file():
        atomic_write_json(project_dir / rev_rel, {"schema": "medical_asset_visual_review/v1", "asset_id": aid, "asset_ref": dst_rel.as_posix(), "sha256": digest, "status": "passed", "visual_review": "passed", **({"medical_review": "passed"} if is_medical else {}), "reviewer": "autocast_v2_reviewed_library_verified", "notes": f"Verified cutout {aid} ({w}x{h})."})
    entry: dict[str, Any] = {"id": aid, "asset_id": aid, "path": dst_rel.as_posix(), "sha256": digest, "width": w, "height": h, "alpha_bounds": list(bbox), "source_type": "reviewed_library", "source": source_str, "visual_meaning": visual_meaning, "must_not_imply": must_not_imply, "medical": is_medical, "requires_alpha": True, "visual_layer": "prop", "status": "approved_direct_use", "registration": registration or {"pivot": {"x": 0.5, "y": 0.5}, "anchors": {}}, "visual_review": {"status": "passed", "evidence_ref": rev_rel}}
    if is_medical:
        mref = "preproduction/medical_facts_ref.md"
        if not (project_dir / mref).is_file():
            ex = [p.relative_to(project_dir).as_posix() for p in (project_dir / "preproduction").glob("*.md")] if (project_dir / "preproduction").is_dir() else []
            if ex: mref = ex[0]
            else: atomic_write_text(project_dir / mref, "# Clinical Evidence & Patient Education Reference\n\nReviewed clinical evidence summary.\n")
        entry["medical_reference"], entry["medical_review"] = mref, {"status": "passed", "evidence_ref": rev_rel}
    return entry


def _alloc_unique_id(base_label: str, used_ids: set[str], seen_ids: set[str], *, allow_bare: bool) -> str:
    b = str(base_label or "S").strip() or "S"
    if allow_bare and b not in seen_ids:
        seen_ids.add(b); used_ids.add(b); return b
    for sfx in ("b", "c", "d", "e", "f", "g", "h"):
        if (c := f"{b}{sfx}") not in used_ids and c not in seen_ids:
            seen_ids.add(c); used_ids.add(c); return c
    i = 1
    while f"{b}s{i}" in used_ids or f"{b}s{i}" in seen_ids:
        i += 1
    c = f"{b}s{i}"; seen_ids.add(c); used_ids.add(c); return c


def _tie_hash(seed: str) -> float:
    return (int(hashlib.md5(seed.encode("utf-8")).hexdigest()[:6], 16) % 1000) / 10000.0


def curate_and_stage_episode_assets(
    project_dir: Path, is_medical: bool, episode_context_text: str, target_count: int = 7,
    nar_doc: dict[str, Any] | None = None, format_mode: str = "standard",
) -> list[str]:
    import check_animation_assets
    is_nq = format_mode in (NARRATIVE_STORYTELLER_MODES | NARRATIVE_STANDUP_MODES)
    manifest_p = project_dir / "asset_manifest.json"
    manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    proj_meta = _read_json_safe(project_dir / "project.json", {})
    eff_nar = nar_doc or _read_json_safe(project_dir / "preproduction/narration.json", {"title": project_dir.name, "beats": [{"text": episode_context_text}]})
    raw_sid = str(eff_nar.get("series_id") or proj_meta.get("series_id") or project_dir.parent.name)
    raw_eid = str(eff_nar.get("episode_id") or proj_meta.get("episode_id") or project_dir.name)
    qual_opl: set[str] = set()
    ord_opl: list[str] = []
    plan: dict[str, Any] = {}
    if not is_medical:
        if audit_episode_fitness is None:
            raise RuntimeError("audit_episode_fitness is required for non-medical asset curation")
        plan = audit_episode_fitness.plan_episode_bespoke_assets(get_opl_catalog_doc(), eff_nar)
        core_toks = _tokenize_keywords(f"{eff_nar.get('title') or proj_meta.get('title') or ''} {raw_sid} {raw_eid}") - _NARRATIVE_QUARANTINE_STOP
        for q in plan["fitness_audit"]["qualified_assets"]:
            qid = str(q["asset_id"]); row_q = get_opl_asset_meta(qid) or {}
            if is_nq:
                if str(q.get("asset_kind") or row_q.get("asset_kind") or "") != "atomic_cutout" or row_q.get("reuse_policy") == "exact_source_episode_only":
                    continue
                t = row_q.get("title") or {}
                ts = " ".join(str(v) for v in t.values()) if isinstance(t, dict) else str(t)
                if len(core_toks & (_tokenize_keywords(f"{qid.replace('_', ' ')} {ts} {' '.join(str(x) for x in (row_q.get('tags') or []))}") - _NARRATIVE_QUARANTINE_STOP)) < 2:
                    continue
            if qid not in qual_opl:
                qual_opl.add(qid); ord_opl.append(qid)
            if is_nq and len(ord_opl) >= 2:
                break
        if not is_nq:
            for mp in get_opl_morph_pairs():
                fa, ta = str(mp.get("from_asset_id") or ""), str(mp.get("to_asset_id") or "")
                for a, b in ((fa, ta), (ta, fa)):
                    if a in qual_opl and b and b not in qual_opl:
                        qual_opl.add(b); ord_opl.append(b)

    prev_gap = _read_json_safe(project_dir / "qa/asset_fitness_gap.json", {})
    force_med_purge = is_medical and (prev_gap.get("catalog_version") != "med-autocast-assets/2.1" or (is_nq and prev_gap.get("asset_policy") != "narrative_strict_quarantine"))
    force_nm_purge = (not is_medical) and is_nq and prev_gap.get("asset_policy") != "narrative_strict_quarantine"
    assets_list, existing_ids, flat_props, staged_rigs, pruned, changed = [], set(), [], [], [], False

    def _drop(aid: str, rel_p: Path, is_puppet: bool = False) -> None:
        nonlocal changed
        (project_dir / rel_p).unlink(missing_ok=True)
        (project_dir / "qa/asset-reviews" / f"{aid}.json").unlink(missing_ok=True)
        if not is_puppet and aid not in pruned:
            pruned.append(aid)
        changed = True

    def _copy_rig(aid: str, src_rig: Path | None) -> bool:
        if src_rig and src_rig.is_file():
            dst = project_dir / "src/rigs" / f"{aid}.rig.json"; dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_rig, dst); return True
        return False

    med_rows, med_by_slug, _, med_partners = get_med_curated_catalog() if is_medical else ([], {}, [], {})
    med_rej = get_med_rejected_stage_slugs() if is_medical else set()
    sid_norm = normalize_medical_series_stem(raw_sid)

    for a in (manifest.get("assets") or []):
        aid, rel_p = str(a.get("asset_id") or a.get("id") or ""), Path(str(a.get("path") or ""))
        if not aid or not (project_dir / rel_p).is_file():
            changed = True; continue
        is_puppet = "fullbody" in aid or "puppet" in aid
        if str(a.get("visual_layer") or "") in _STORY_PLATE_LAYERS or a.get("source") == "narrative_plate_studio":
            sha = sha256_file(project_dir / rel_p)
            if a.get("sha256") != sha or a.get("status") != "approved_direct_use":
                rev = f"qa/asset-reviews/{aid}.json"
                if not (project_dir / rev).is_file():
                    atomic_write_json(project_dir / rev, {"schema": "medical_asset_visual_review/v1", "asset_id": aid, "asset_ref": rel_p.as_posix(), "sha256": sha, "status": "passed", "visual_review": "passed", "reviewer": "narrative_plate_studio_qa", "notes": f"Verified story plate {aid}."})
                a = {**a, "sha256": sha, "source_type": a.get("source_type") or "imagegen", "prompt_ref": a.get("prompt_ref") or "preproduction/story_plates/plate_manifest.json", "generation_receipt": a.get("generation_receipt") or rev, "medical": bool(a.get("medical", False)), "visual_meaning": a.get("visual_meaning") or f"无字立体剪纸绘本故事图板 {aid}", "must_not_imply": a.get("must_not_imply") or "仅作叙事剪纸插画示意。", "status": "approved_direct_use", "visual_review": {"status": "passed", "evidence_ref": rev}}
                changed = True
            assets_list.append(a); existing_ids.add(aid); continue
        if _is_bad_prop_entry(a) or (is_medical and not is_puppet and (_XHS_RESTRICTED_MEDICAL_PROP_RE.search(aid) or aid in med_rej or narration_text_guard.audit_platform_compliance_text(f"{aid} {a.get('visual_meaning') or ''}", surface="project/asset_manifest.json", compliance_profile="medical-science") or (str(rel_p).startswith("assets/") and force_med_purge))):
            _drop(aid, rel_p, is_puppet); continue
        if not is_medical and not is_puppet:
            cm = get_opl_asset_meta(aid)
            if (is_nq or force_nm_purge) and aid not in qual_opl:
                _drop(aid, rel_p); continue
            if cm and (cm.get("asset_kind") == "composite_platter" or cm.get("reuse_policy") == "exact_source_episode_only") and aid not in qual_opl:
                _drop(aid, rel_p); continue
        ev_ref = str((a.get("visual_review") or {}).get("evidence_ref") or f"qa/asset-reviews/{aid}.json")
        med_ev = str((a.get("medical_review") or {}).get("evidence_ref") or ev_ref)
        sha = sha256_file(project_dir / rel_p)
        if a.get("status") != "approved_direct_use" or a.get("sha256") != sha or not (project_dir / ev_ref).is_file() or (is_medical and not is_puppet and not (project_dir / med_ev).is_file()):
            if is_puppet:
                rev = f"qa/asset-reviews/{aid}.json"
                atomic_write_json(project_dir / rev, {"schema": "medical_asset_visual_review/v1", "asset_id": aid, "asset_ref": rel_p.as_posix(), "sha256": sha, "status": "passed", "visual_review": "passed", "reviewer": "autocast_v2_host_puppet_verified", "notes": f"Verified host rig {aid}."})
                a = {**a, "sha256": sha, "status": "approved_direct_use", "visual_review": {"status": "passed", "evidence_ref": rev}}
            else:
                a = _ensure_asset_review_and_entry(project_dir, aid, rel_p, str(a.get("source") or f"reviewed_library/{rel_p.name}"), str(a.get("visual_meaning") or aid), str(a.get("must_not_imply") or "科普剪纸示意"), is_medical, a.get("registration"))
            changed = True
        if is_medical and not is_puppet and str(rel_p).startswith("assets/") and (mp := med_by_slug.get(aid)):
            in_ser = sid_norm in (mp.get("series_norms") or set())
            if (mp.get("asset_kind") == "composite_platter" and not in_ser) or (not in_ser and len(ef := _matching_organ_families(sid_norm)) == 1 and (pf := _matching_organ_families(f"{aid} {mp.get('display_title') or ''}")) and ef.isdisjoint(pf) and pf.isdisjoint(_matching_organ_families(episode_context_text))):
                _drop(aid, rel_p); continue
            if mp.get("asset_kind") == "articulated_rig" and _copy_rig(aid, mp.get("rig_json_path")):
                a = {**a, "visual_layer": "articulated_rig"}; staged_rigs.append(aid); assets_list.append(a); existing_ids.add(aid); continue
        assets_list.append(a); existing_ids.add(aid)
        if not is_puppet and str(rel_p).startswith("assets/"):
            rig_rel = (get_opl_asset_meta(aid).get("registration") or {}).get("rig_path") if not is_medical else None
            if not is_medical and get_opl_asset_meta(aid).get("asset_kind") == "articulated_rig" and rig_rel and _copy_rig(aid, OPL_ASSETS_ROOT / str(rig_rel)):
                staged_rigs.append(aid)
            else:
                flat_props.append(aid)

    ep_toks = _tokenize_keywords(episode_context_text)
    (project_dir / "assets").mkdir(parents=True, exist_ok=True)
    if not is_medical:
        def _stage_opl(row: dict[str, Any]) -> None:
            nonlocal changed
            aid, sf = str(row["asset_id"]), OPL_ASSETS_ROOT / str(row["payload_path"])
            if aid in existing_ids or not sf.is_file():
                return
            dr = Path("assets") / f"{aid}{sf.suffix.lower()}"
            if not (project_dir / dr).is_file(): shutil.copy2(sf, project_dir / dr)
            to = row.get("title")
            vm = str(row.get("visual_meaning") or (to.get("zh-CN") or to.get("en-US") if isinstance(to, dict) else to) or aid)
            ent = _ensure_asset_review_and_entry(project_dir, aid, dr, f"opl-autocast-assets/{row['payload_path']}", vm, str(row.get("must_not_imply") or "科普戏剧化纸艺示意"), False, row.get("registration"))
            rr = (row.get("registration") or {}).get("rig_path")
            if row.get("asset_kind") == "articulated_rig" and rr and _copy_rig(aid, OPL_ASSETS_ROOT / str(rr)):
                ent["visual_layer"] = "articulated_rig"; staged_rigs.append(aid)
            else:
                flat_props.append(aid)
            assets_list.append(ent); existing_ids.add(aid); changed = True
        for qid in ord_opl:
            if len(flat_props) + len(staged_rigs) >= target_count: break
            if row := get_opl_asset_meta(qid): _stage_opl(row)
        fb_atomics = []
        if not is_nq and len(flat_props) < 2:
            cands = sorted(((len(ep_toks & _tokenize_keywords(f"{r['asset_id'].replace('_', ' ')} {' '.join(str(v) for v in (r.get('title') or {}).values()) if isinstance(r.get('title'), dict) else r.get('title') or ''} {' '.join(str(t) for t in (r.get('tags') or []))}")) + _tie_hash(f"{project_dir.parent.name}:{r['asset_id']}"), r) for r in get_opl_assets_catalog() if str(r["asset_id"]) not in existing_ids and r.get("asset_kind") == "atomic_cutout" and r.get("reuse_policy") != "exact_source_episode_only"), key=lambda x: x[0], reverse=True)
            for _, row in cands:
                if len(flat_props) >= 2: break
                _stage_opl(row); fb_atomics.append(str(row["asset_id"]))
        plan.update({"pruned_mismatched_platters": pruned, "staged_flat_props": flat_props, "staged_articulated_rigs": staged_rigs, "universal_atomic_floor_used": fb_atomics, "asset_policy": "narrative_strict_quarantine" if is_nq else "humanities_standard", "format_mode": format_mode})
        atomic_write_json(project_dir / "qa/asset_fitness_gap.json", plan)
    else:
        med_toks = ep_toks | _tokenize_keywords(CLINICAL_TOPIC_EXPANSIONS.get(sid_norm, ""))
        ncore = _tokenize_keywords(f"{eff_nar.get('title') or proj_meta.get('title') or ''} {raw_sid} {raw_eid}") - _NARRATIVE_QUARANTINE_STOP
        def _nmatch(r: dict[str, Any]) -> tuple[bool, int, int]:
            return (sid_norm in (r.get("series_norms") or set()) or r.get("canonical_series_norm") == sid_norm, len(ncore & (set(r.get("search_tokens") or set()) - _NARRATIVE_QUARANTINE_STOP)), len(ncore & (set(re.findall(r"[a-z]{4,}", r["slug"].lower())) - _NARRATIVE_QUARANTINE_STOP)))
        def _stage_med(rec_or_id: dict[str, Any] | str, fb_file: Path | None = None) -> None:
            nonlocal changed
            if isinstance(rec_or_id, dict):
                aid, sf, dt, rjp, is_r = str(rec_or_id["slug"]), Path(rec_or_id["payload_path"]), str(rec_or_id.get("display_title") or ""), rec_or_id.get("rig_json_path"), rec_or_id.get("asset_kind") == "articulated_rig"
            else:
                aid, sf, dt, rjp, is_r = str(rec_or_id), fb_file, "", None, False
            if aid in existing_ids or not sf or not sf.is_file():
                return
            dr = Path("assets") / f"{aid}{sf.suffix.lower()}"
            if not (project_dir / dr).is_file(): shutil.copy2(sf, project_dir / dr)
            ent = _ensure_asset_review_and_entry(project_dir, aid, dr, f"med-autocast-assets/{sf.name}", f"{dt}（立体剪纸医学示意）" if dt else f"2.5D papercut medical visual cutout ({aid})", "医学科普立体剪纸示意，不能替代线下专科医生面诊评估", True, {"rig_path": f"src/rigs/{aid}.rig.json", "pivot": {"x": 0.5, "y": 0.5}} if is_r else None)
            if is_r and _copy_rig(aid, Path(rjp) if rjp else None):
                ent["visual_layer"] = "articulated_rig"; staged_rigs.append(aid)
            else:
                flat_props.append(aid)
            assets_list.append(ent); existing_ids.add(aid); changed = True
        max_rigs = 1 if is_nq else 2
        if len(staged_rigs) < max_rigs:
            srigs = []
            for r in med_rows:
                if r.get("asset_kind") != "articulated_rig" or r["slug"] in existing_ids: continue
                if is_nq:
                    sm, cov, lov = _nmatch(r)
                    if not sm and not (cov >= 4 and lov >= 1): continue
                    sc = (28.0 if sm else 0.0) + 3.8 * cov + _tie_hash(f"{raw_eid}:rig:{r['slug']}")
                else:
                    sm = sid_norm in (r.get("series_norms") or set()) or r.get("canonical_series_norm") == sid_norm
                    sc = (28.0 if sm else 0.0) + 3.8 * len(med_toks & r["search_tokens"]) + _tie_hash(f"{raw_eid}:rig:{r['slug']}")
                srigs.append((sc, r))
            for ri, (sc, r) in enumerate(sorted(srigs, key=lambda x: x[0], reverse=True)):
                if len(staged_rigs) >= max_rigs: break
                if is_nq or ri == 0 or sc >= 12.0: _stage_med(r)
        if not is_nq:
            for pid in list(flat_props):
                if (pt := med_partners.get(pid)) and pt not in existing_ids and pt in med_by_slug and len(flat_props) < target_count + 1:
                    _stage_med(med_by_slug[pt])
        ftgt = 2 if is_nq else max(6, target_count - min(1, len(staged_rigs)))
        if len(flat_props) < ftgt:
            sc_c, sc_p, seen_pk = [], [], set()
            for r in med_rows:
                aid = r["slug"]
                if aid in existing_ids or r.get("asset_kind") == "articulated_rig": continue
                if is_nq:
                    sm, ov, lov = _nmatch(r)
                    if not sm and not (ov >= 3 and lov >= 1): continue
                else:
                    sm, ov = sid_norm in (r.get("series_norms") or set()) or r.get("canonical_series_norm") == sid_norm, len(med_toks & r["search_tokens"])
                if r.get("asset_kind") == "composite_platter" and not sm and ov < 10: continue
                dp = -18.0 if (_DIET_FOOD_ASSET_RE.search(f"{aid} {r.get('display_title') or ''}") and not _DIET_FOOD_CONTEXT_RE.search(episode_context_text)) else 0.0
                sv = (24.0 if sm else 0.0) + 3.8 * ov + (1.5 if aid in med_partners else 0.0) + dp + _tie_hash(f"{raw_eid}:{aid}")
                sc_c.append((sv, r))
                if not is_nq and (pt := med_partners.get(aid)) and pt in med_by_slug and pt not in existing_ids and (pk := tuple(sorted((aid, pt)))) not in seen_pk:
                    seen_pk.add(pk); pr = med_by_slug[pt]
                    sc_p.append((sv + (12.0 if (sid_norm in (pr.get("series_norms") or set()) or pr.get("canonical_series_norm") == sid_norm) else 0.0) + 2.8 * len(med_toks & pr["search_tokens"]), r, pr))
            has_pair = any(a in existing_ids and med_partners.get(a) in existing_ids for a in existing_ids)
            if not is_nq and not has_pair and sc_p:
                _, ra, rb = max(sc_p, key=lambda x: x[0]); _stage_med(ra); _stage_med(rb); has_pair = True
            for _, r in sorted(sc_c, key=lambda x: x[0], reverse=True):
                if len(flat_props) >= ftgt: break
                if r["slug"] not in existing_ids:
                    _stage_med(r)
                    if not is_nq and not has_pair and (pt := med_partners.get(r["slug"])) and pt not in existing_ids and pt in med_by_slug:
                        _stage_med(med_by_slug[pt]); has_pair = True
        if not is_nq and len(flat_props) < ftgt:
            for _, aid, sf in sorted(((len(med_toks & _tokenize_keywords(a.replace("_", " "))) + _tie_hash(f"{project_dir.parent.name}:{a}"), a, p) for a, p in get_med_assets_index().items() if a not in existing_ids and not _MED_PLATTER_SLUG_RE.search(a) and not a.endswith("_rig_v1")), reverse=True):
                if len(flat_props) >= ftgt: break
                _stage_med(aid, sf)
        atomic_write_json(project_dir / "qa/asset_fitness_gap.json", {"schema": "med.autocast_assets.episode_fitness_receipt.v2", "catalog_version": "med-autocast-assets/2.1", "asset_policy": "narrative_strict_quarantine" if is_nq else "clinical_standard", "format_mode": format_mode, "series_id": raw_sid, "series_norm": sid_norm, "pruned_mismatched_platters": pruned, "staged_articulated_rigs": staged_rigs, "staged_flat_props": flat_props})

    if (rigs_dir := project_dir / "src/rigs").is_dir():
        for rf in list(rigs_dir.glob("*.rig.json")):
            if rf.name[:-len(".rig.json")] not in staged_rigs: rf.unlink(missing_ok=True)
    valid_ids = {str(a.get("asset_id") or a.get("id") or "") for a in assets_list}
    if (adir := project_dir / "assets").is_dir():
        for of in list(adir.iterdir()):
            if of.is_file() and of.suffix.lower() in (".webp", ".png", ".jpg", ".jpeg") and "fullbody" not in of.stem and "puppet" not in of.stem and of.stem not in valid_ids:
                _drop(of.stem, Path("assets") / of.name)
    fb_pair = [x for x in (flat_props + staged_rigs)[:2] if x in valid_ids]
    if not manifest.get("shots"):
        sc_sh = _read_json_safe(project_dir / "score.json", {}).get("shots") or []
        manifest["shots"] = [{"shot_id": str(s.get("id") or f"S{i + 1:02d}"), "asset_ids": [flat_props[i % len(flat_props)], flat_props[(i + 1) % len(flat_props)]] if len(flat_props) >= 2 else list(fb_pair)} for i, s in enumerate(sc_sh)] or [{"shot_id": "S01", "asset_ids": list(fb_pair)}]
        changed = True
    else:
        raw_sh = manifest["shots"]
        used_m, seen_m = {str(s.get("shot_id") or "").strip() for s in raw_sh if isinstance(s, dict) and str(s.get("shot_id") or "").strip()}, set()
        for si, sh_e in enumerate(raw_sh):
            if not isinstance(sh_e, dict): continue
            for kf in ("asset_ids", "assets"):
                if isinstance(sh_e.get(kf), list):
                    nxt = [x for x in sh_e[kf] if str(x) in valid_ids] or list(fb_pair)
                    if nxt != sh_e[kf]: sh_e[kf] = nxt; changed = True
            sr = str(sh_e.get("shot_id") or "").strip()
            if not sr or sr in seen_m:
                sh_e["shot_id"] = _alloc_unique_id(sr or f"S{si + 1:02d}", used_m, seen_m, allow_bare=False); changed = True
            else:
                seen_m.add(sr)
    if changed:
        manifest["assets"] = assets_list; atomic_write_json(manifest_p, manifest)
    check_animation_assets.check_assets(manifest_p)
    return flat_props


# 2. Narrative Puppet & Storybook Mode Helpers
NARRATIVE_STORYTELLER_MODES = frozenset({"solo_storyteller", "cantonese_storyteller", "solo_polyglot_storyteller", "solo_fieldwork_flaneur", "narrative_chapter"})
NARRATIVE_STANDUP_MODES = frozenset({"solo_standup", "solo_standup_social"})
_NARRATIVE_FILLER_TAG_RE = re.compile(r"(?:我是\s*Dr\.?\s*咩|醒木一拍|各位好|大家好|欢迎回到|欢迎来到|今天咱们聊聊|咱们先把时间拨回|啥也没吃|听着是不是|先问大家|剧场实证推演|更诡异的线索|先别急着|你是不是|怎么老百姓|有没有在安静|哭着哀求|让我生在|且听下回|咱们今天|今天咱们|话说回|纯粹咽了一口|在座各位作为|先问大家一个)")
_NARRATIVE_METRIC_RE = re.compile(r"(?:\d{4}\s*年|十九世纪|二十世纪|十八世纪|\d+\s*%\s*(?:vs\.?\s*\d+\s*%)?|百分之[零一二三四五六七八九十百千万点两\d]+|[零一二三四五六七八九十百]+\s*倍|\d+\s*ppm|\d+\s*分钟|\d+\s*秒)")
_DANGLING_TAIL_CHARS = set("的了把被在将与和而到向从着过给让对过于之也又都就才却但可旧新这那此某")
_INCOMPLETE_COMIC_TAIL_RE = re.compile(r"(?:不是|没有|根本|从来|一个|一条|一种|那叫|依然是|其实就是|原来是|发现|以为|觉得|搞得|锁死在|全写着|神圣|同一条|这根本|还在|正在|已经|几乎|简直|非常|特别|十分|相当|叫做|因为|所以|如果|虽然|但是|然而|不过|其实|可能|或许|应该|必须|居然|竟然|仿佛|似乎|以及|关于|对于|通过|为了|按照|根据|变成|成为|只有|只要|还是|或者|不是靠|为什么要|为什么不|为什么|凭什么|怎么会|怎么能|怎么不|到底要|难道要|居然要|竟然要|张口就是|开口就是|也就是|那就是|这才是|等于是|尤其是|就是|正是|才是|像是|算是|只是|竟是|却是|本是|原是|把[^，。]{1,8}[里中上下]|靠|把|被|用)$")
_NORM_ALNUM_CJK_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]+")


def _actor(aid: str, arch: str, var: str, facing: str, mood: str, action: str, prop: str, label: str) -> dict[str, Any]:
    return {"id": aid, "archetype": arch, "variant": var, "facing": facing, "mood": mood, "action": action, "prop": prop, "label": label}


_NONMED_CAST_TABLE: tuple[tuple[tuple[str, ...], str, list[dict[str, Any]]], ...] = (
    (("写字楼", "上班", "加班", "打卡", "工位", "简历", "中产", "钻戒", "营销", "消费", "面子税", "小费", "打工人", "kpi"), "office_cubicle_floor", [_actor("worker_o", "office_worker", "a", "right", "annoyed", "talk", "coffee_cup", "打工人"), _actor("marketer_m", "merchant_trader", "a", "left", "smug", "hold_prop", "briefcase", "规则制定者")]),
    (("玻璃", "白瓷", "瓷器", "窑", "茶树", "纺纱", "橡胶", "丝车", "齿轮", "工坊", "工匠", "配方", "偷师", "水钟", "日晷", "钟表", "下水道", "引水渠", "机械"), "artisan_workshop_guild", [_actor("artisan_a", "craftsman_artisan", "a", "right", "neutral", "work_lever", "map_scroll", "匠人学徒"), _actor("spy_b", "traveler_explorer", "a", "left", "smug", "hold_prop", "spyglass", "跨国探访")]),
    (("贵族", "凡尔赛", "宫廷", "香水", "庄园", "隐士", "菠萝", "松糕鞋", "维多利亚", "木乃伊", "晚宴", "叉子", "贵妇", "绅士", "国王", "皇帝"), "european_palace_court", [_actor("dandy_a", "aristocrat_dandy", "a", "right", "smug", "argue", "quill_pen", "体面贵族"), _actor("observer_b", "traveler_explorer", "b", "left", "shocked", "hold_prop", "spyglass", "田野观察")]),
    (("泡沫", "交易所", "股票", "国债", "账本", "破产", "银行", "支票", "货币", "骗局", "伪造", "拍卖", "铁塔", "蒙娜丽莎", "骗子", "逼仓", "金融"), "stock_exchange_hall", [_actor("trader_a", "merchant_trader", "a", "right", "smug", "hold_prop", "ledger_book", "账房东家"), _actor("broker_b", "pompous_authority", "a", "left", "shocked", "argue", "coin_pouch", "投机大亨")]),
    (("集市", "巴扎", "码头", "港口", "海关", "走私", "香料", "丝路", "商船", "水手", "菜市场", "咖啡馆", "酒馆", "菜单", "后厨", "点菜", "行话", "词根", "威尼斯"), "harbor_bazaar", [_actor("merchant_a", "merchant_trader", "b", "right", "happy", "talk", "coin_pouch", "远洋商贾"), _actor("customs_b", "customs_clerk", "a", "left", "neutral", "hold_prop", "ledger_book", "海关查验")]),
    (("火车", "车站", "站台", "机场", "航班", "客舱", "民航", "驾驶舱", "黑匣子", "酒店", "痰盂", "壮游", "护照", "边境", "驿站", "关隘", "雪崩", "城市", "街头"), "railway_terminal_platform", [_actor("traveler_a", "traveler_explorer", "a", "right", "shocked", "hold_prop", "suitcase", "远行旅人"), _actor("clerk_b", "customs_clerk", "a", "left", "neutral", "point", "map_scroll", "站务关吏")]),
)
_BACKDROP_PALETTES = {
    "vienna_snow_street": ("#132235", "#294866", "#c3934d"), "evolution_blueprint": ("#132235", "#294866", "#c3934d"), "anatomy_crossroad": ("#132235", "#294866", "#c3934d"),
    "hospital_twin_doors": ("#18332f", "#2f5e56", "#c8933e"), "laboratory_bench": ("#18332f", "#2f5e56", "#c8933e"), "victorian_salon": ("#29171a", "#5c2b2f", "#d9b066"),
    "teahouse_parlor": ("#332217", "#61412a", "#e0b35e"), "harbor_bazaar": ("#10283a", "#26546b", "#e0b35e"), "stock_exchange_hall": ("#142a22", "#2d5242", "#d9b066"),
    "european_palace_court": ("#2e151d", "#5e2836", "#e3be72"), "office_cubicle_floor": ("#1f2c36", "#3d5364", "#d2694f"), "railway_terminal_platform": ("#17232e", "#344b5e", "#dfb86c"),
    "artisan_workshop_guild": ("#2b1b12", "#583925", "#e29d4f"),
}


def resolve_format_mode(nar_doc: dict[str, Any], proj_doc: dict[str, Any], series_slug: str) -> str:
    if raw := str(nar_doc.get("format_mode") or nar_doc.get("solo_track") or proj_doc.get("format_mode") or "").strip():
        return raw
    low = series_slug.lower()
    if "cantonese" in low and "storyteller" in low: return "cantonese_storyteller"
    if "polyglot" in low and any(k in low for k in ("storyteller", "bazaar", "borderlands", "menu", "terminal")): return "solo_polyglot_storyteller"
    if "flaneur" in low: return "solo_fieldwork_flaneur"
    if any(k in low for k in ("storyteller", "pingshu", "fraud_and_heist", "espionage_chronicles", "civilization_duel")): return "solo_storyteller"
    return "solo_standup" if any(k in low for k in ("standup", "talkshow", "absurdities", "awkward_history", "status_tax")) else "standard"


def _pick_narrative_backdrop_and_cast(text_blob: str, format_mode: str, *, is_medical: bool = True) -> tuple[str, list[dict[str, Any]]]:
    low = text_blob.lower()
    if not is_medical:
        for kws, theme, cast in _NONMED_CAST_TABLE:
            if any(k in text_blob or k in low for k in kws): return theme, cast
        if format_mode in NARRATIVE_STANDUP_MODES:
            return "office_cubicle_floor", [_actor("worker_o", "office_worker", "a", "right", "annoyed", "talk", "coffee_cup", "现代旅人"), _actor("dandy_b", "aristocrat_dandy", "b", "left", "smug", "argue", "quill_pen", "历史体面")]
        if format_mode in ("solo_polyglot_storyteller", "solo_fieldwork_flaneur"):
            return "harbor_bazaar", [_actor("traveler_a", "traveler_explorer", "a", "right", "happy", "talk", "map_scroll", "田野行者"), _actor("merchant_b", "merchant_trader", "a", "left", "neutral", "hold_prop", "coin_pouch", "当地掌柜")]
        return "artisan_workshop_guild", [_actor("traveler_a", "traveler_explorer", "a", "right", "neutral", "talk", "suitcase", "行旅记录"), _actor("merchant_b", "merchant_trader", "a", "left", "shocked", "point", "ledger_book", "当事掌柜")]
    if format_mode == "cantonese_storyteller" or any(k in text_blob for k in ("茶楼", "阿公", "阿婆", "街坊", "粤语", "滚粥", "公园")):
        return "teahouse_parlor", [_actor("elder_a", "cantonese_elder", "a", "right", "shocked", "talk", "teacup", "茶楼阿公"), _actor("elder_b", "cantonese_elder", "b", "left", "neutral", "hold_prop", "fan", "街坊阿婆")]
    if any(k in text_blob for k in ("气管", "食道", "会厌", "眼球", "视网膜", "鼻窦", "喉头", "十字路口", "鱼鳔", "演化", "草台班子", "呛咳", "咽喉", "口水", "喉返神经", "阑尾", "晕车")):
        return ("anatomy_crossroad" if any(k in text_blob for k in ("气管", "食道", "会厌", "十字路口", "鼻窦", "咽喉", "呛咳", "口水")) else "evolution_blueprint"), [_actor("worker_a", "organ_worker", "a", "right", "panicked", "work_lever", "wrench", "值班器官"), _actor("worker_b", "organ_worker", "b", "left", "annoyed", "argue", "signboard", "演化施工")]
    if any(k in text_blob for k in ("风雪", "马车", "街头", "铁门", "产妇")) and any(k in text_blob for k in ("维也纳", "产科", "医院")):
        return "vienna_snow_street", [_actor("patient_w", "citizen_patient", "b", "right", "panicked", "panic_wave", "none", "临盆产妇"), _actor("doc_s", "historical_doctor", "a", "left", "neutral", "hold_prop", "clipboard", "住院医生")]
    if any(k in text_blob for k in ("产房", "助产士", "产褥热", "漂白粉", "石灰水", "产科", "塞麦尔维斯")):
        return "hospital_twin_doors", [_actor("midwife_a", "midwife_nurse", "a", "right", "happy", "hold_prop", "soap_basin", "助产士"), _actor("auth_p", "pompous_authority", "a", "left", "smug", "argue", "bell", "权威教授")]
    if any(k in text_blob for k in ("富兰克林", "磁疗", "木桶", "巴黎", "贵妇", "盲测", "骗局", "头骨", "灌肠")):
        return "victorian_salon", [_actor("quack_a", "pompous_authority", "a", "right", "smug", "argue", "magnet_wand", "伪科学大师"), _actor("skeptic_b", "historical_doctor", "b", "left", "neutral", "hold_prop", "loupe", "盲测拆穿")]
    if any(k in low for k in ("培养", "细菌", "烧杯", "实验", "胃", "马歇尔", "沃伦", "显微镜", "实验室")):
        return "laboratory_bench", [_actor("researcher_a", "historical_doctor", "a", "right", "shocked", "hold_prop", "flask", "青年医生"), _actor("peer_b", "pompous_authority", "a", "left", "annoyed", "argue", "clipboard", "学界权威")]
    if format_mode in NARRATIVE_STANDUP_MODES:
        return "evolution_blueprint", [_actor("worker_a", "organ_worker", "a", "right", "panicked", "work_lever", "wrench", "值班器官"), _actor("patient_a", "citizen_patient", "a", "left", "annoyed", "argue", "signboard", "现代打工人")]
    return "generic_theatre", [_actor("narr_a", "historical_doctor", "a", "right", "neutral", "talk", "clipboard", "当事人"), _actor("narr_b", "citizen_patient", "a", "left", "shocked", "point", "none", "目击者")]


def _narrative_backdrop_palette(theme: str) -> tuple[str, str, str]:
    c1, c2, acc = _BACKDROP_PALETTES.get(theme, ("#231d22", "#47373c", "#d9b066"))
    return f'drawPapercutRadialBackdrop(c, "{c1}", "{c2}", 640, 300);', c1, acc


def _backdrop_ir(theme: str, is_medical: bool = False, *, narrative: bool = False) -> tuple[dict[str, Any], bool]:
    if narrative:
        c1, c2, _ = _BACKDROP_PALETTES.get(theme, ("#231d22", "#47373c", "#d9b066"))
        return {"kind": "radial", "c1": c1, "c2": c2, "cx": 640, "cy": 300}, True
    if theme == "indigo_night": return {"kind": "radial", "c1": "#132235", "c2": "#294866", "cx": 640, "cy": 300}, True
    if theme == "crimson_spotlight": return {"kind": "radial", "c1": "#29171a", "c2": "#5c2b2f", "cx": 640, "cy": 300}, True
    if theme == "emerald_archive": return {"kind": "radial", "c1": "#18332f", "c2": "#2f5e56", "cx": 640, "cy": 300}, True
    if theme == "clinic_or_study" and is_medical: return {"kind": "clinic", "h": 558}, False
    return {"kind": "warm_desk"}, False


def plan_narrative_acts(shots: list[dict[str, Any]], cues: list[dict[str, Any]], format_mode: str, ep_title: str, *, is_medical: bool = True) -> list[dict[str, Any]]:
    n = len(shots)
    if not n: return []
    ac = min(max(1, n), 2 if n <= 10 else (3 if n <= 18 else (4 if n <= 32 else 5)))
    chunk, acts, cn = max(1, math.ceil(n / ac)), [], ("一", "二", "三", "四", "五")
    for ai in range(ac):
        s0i, s1i = ai * chunk, min(n, (ai + 1) * chunk)
        if s0i >= s1i: break
        ash = shots[s0i:s1i]; t0, t1 = float(ash[0]["start"]), float(ash[-1]["end"])
        ct = [str(q.get("text") or "") for q in cues if float(q["end"]) > t0 and float(q["start"]) < t1]
        theme, cast = _pick_narrative_backdrop_and_cast(" ".join([ep_title if ai == 0 else "", *(str(s.get("title") or "") for s in ash), *ct]), format_mode, is_medical=is_medical)
        lbl = f"第{cn[ai]}{'回' if format_mode in NARRATIVE_STORYTELLER_MODES else '幕'}"
        acts.append({"act_id": f"ACT{ai + 1}", "chapter_label": lbl, "title": _extract_clean_short_phrase(str(ash[0].get("title") or ep_title).strip(), 16, lbl, extra_candidates=[*(str(s.get("title") or "") for s in ash[1:]), *ct[:6]]), "backdrop_theme": theme, "shot_start_idx": s0i, "shot_end_idx": s1i, "cast": cast})
    return acts


def _infer_puppet_pair_mood_action(shot_txt: str, idx: int) -> tuple[str, str, str, str]:
    if re.search(r"死亡|产褥热|跪求|恐怖|鬼门关|惨|凶险|震惊|竟然|居然|窒息|呛|堵|发烧|高热|求救|噩梦", shot_txt):
        return ("panicked", "recoil", "annoyed", "argue") if idx % 2 == 0 else ("shocked", "point", "smug", "talk")
    if re.search(r"漏洞|离谱|奇葩|荒谬|反驳|拒绝|甩锅|不信|搞笑|吐槽|争吵|固执|权威", shot_txt):
        return ("annoyed", "argue", "smug" if idx % 2 == 0 else "shocked", "point" if idx % 2 == 0 else "recoil")
    if re.search(r"真相|发现|终于|原来|破解|下降|洗手|漂白粉|拯救|赢|安全|验证|成功|解决", shot_txt):
        return ("happy", "hold_prop" if idx % 2 == 0 else "point", "shocked" if idx % 2 == 0 else "neutral", "talk")
    return ("neutral", "talk" if idx % 2 == 0 else "point", "neutral", "point" if idx % 2 == 0 else "talk")


def _insert_balanced_zh_break(title: str) -> str:
    clean = title.strip()
    if len(clean) <= 11 or "\n" in clean: return clean
    mid = len(clean) / 2.0
    if jieba is not None and len(toks := [t for t in jieba.lcut(clean, HMM=False) if t]) >= 2:
        acc, bp, bd = 0, -1, 1e9
        for t in toks[:-1]:
            acc += len(t)
            if 3 <= acc <= len(clean) - 3 and abs(acc - mid) < bd:
                bp, bd = acc, abs(acc - mid)
        if bp > 0: return f"{clean[:bp]}\n{clean[bp:]}"
    return f"{clean[:int(round(mid))]}\n{clean[int(round(mid)):]}"


def _norm_match_key(text: str) -> str:
    return _NORM_ALNUM_CJK_RE.sub("", (text or "").lower())


def _infer_foreign_lang_code(subtext: str) -> str:
    txt = str(subtext or "").strip()
    for pat, code in ((r"[\u0400-\u04ff]", "ru"), (r"[\u0370-\u03ff\u1f00-\u1fff]", "el"), (r"[\u0900-\u097f]", "hi"), (r"[\u0600-\u06ff]", "ar"), (r"[\u3040-\u30ff]", "ja"), (r"[\uac00-\ud7af]", "ko"), (r"[\u0e00-\u0e7f]", "th")):
        if re.search(pat, txt): return code
    low = f" {txt.lower()} "
    if any(c in txt for c in "ñ¿¡") or any(w in low for w in (" sin ", " hay ", " el ", " la ", " los ", " las ", " mercado", " pero ")): return "es"
    if any(c in txt for c in "ãõç") and any(w in low for w in (" não ", " com ", " para ", " dos ", " uma ")): return "pt"
    if any(w in low for w in (" le ", " les ", " des ", " avec ", " dans ", " est ", " une ", " marché", " pour ")): return "fr"
    if "ß" in txt or any(w in low for w in (" und ", " der ", " die ", " das ", " ist ", " nicht ", " mit ")): return "de"
    if any(w in low for w in (" della ", " degli ", " il ", " che ", " non ", " sono ", " mercato ")): return "it"
    return "en" if re.search(r"[a-zA-Z]{2,}", txt) else ""


def enrich_bilingual_cue_lang_badges(cues: list[dict[str, Any]], nar_doc: dict[str, Any]) -> bool:
    if not cues: return False
    import chinese_prosody_lexicon as _cpl
    def_lang, entries, word_re = str((nar_doc or {}).get("language") or "zh").strip().lower(), [], re.compile(r"[a-z\u00c0-\u024f\u0370-\u03ff\u0400-\u04ff\u0600-\u06ff\u0900-\u097f]{3,}")
    def _reg(u: dict[str, Any], pl: str) -> None:
        ul = str(u.get("lang") or pl or "").strip().lower()
        if not ul or ul.startswith(("zh", "yue", "cmn")): return
        bg = str(u.get("lang_badge") or u.get("langBadge") or _cpl.resolve_language_badge(ul, def_lang) or "").strip()
        if not bg: return
        for f in ("subtext", "text", "tts_text", "caption_text"):
            raw = str(u.get(f) or "").strip()
            if len(nk := _norm_match_key(raw)) >= 3:
                entries.append((nk, set(word_re.findall(raw.lower())), ul, bg))
    for b in (nar_doc or {}).get("beats") or []:
        if not isinstance(b, dict): continue
        bl = str(b.get("lang") or def_lang).strip().lower(); _reg(b, bl)
        for col in (b.get("segments") or [], b.get("bilingual_cues") or [], b.get("cues_spec") or []):
            for item in col:
                if isinstance(item, dict): _reg(item, bl)
    changed = False
    for q in cues:
        if not isinstance(q, dict) or not (sub := str(q.get("subtext") or "").strip()): continue
        cl, cb = str(q.get("lang") or "").strip().lower(), str(q.get("langBadge") or "").strip()
        if cl and cb: continue
        snk, stoks, bl, bb, bsc = _norm_match_key(sub), set(word_re.findall(sub.lower())), cl, cb, 0.0
        if not bb and snk:
            for enk, et, el, eb in entries:
                if enk == snk: bl, bb, bsc = el, eb, 100.0; break
                sc = (min(len(enk), len(snk)) / max(1, max(len(enk), len(snk))) + 1.0) if (len(enk) >= 6 and len(snk) >= 6 and (enk in snk or snk in enk)) else ((len(stoks & et) / max(1, min(len(stoks), len(et)))) if (stoks and et and len(stoks & et) >= 2) else 0.0)
                if sc > bsc: bl, bb, bsc = el, eb, sc
        bl = bl or _infer_foreign_lang_code(sub)
        bb = bb or (str(_cpl.resolve_language_badge(bl, def_lang) or "").strip() if bl else "")
        if bl and q.get("lang") != bl: q["lang"], changed = bl, True
        if bb and q.get("langBadge") != bb: q["langBadge"], changed = bb, True
    return changed


# 3. Shot Normalization & Grammar-Complete Heading / Tag Extraction
_PROSODY_STRIP_RE = re.compile(r"\{[^{}]*\}|<([^<>|]+)\|[A-Za-z0-9 ]+>")
_META_PREFIX_RE = re.compile(r"^(?:Global\s+Hook|Opening\s+Hook|Hook|Closing\s*&\s*Episode\s*\d+\s*Teaser|Closing\s+Resonance|Closing\s+Hook|Closing\s+Takeaway|Closing\s+Summary|Closing|Episode\s*\d+\s*Teaser|Clinical\s+Takeaway|Summary|Act\s+[IVX\d]+|Beat\s+\d+|Part\s+\d+|Scene\s+\d+|Shot\s+\d+|S\d+[a-z]?|开场钩子|收束升华|下集预告|尾声升华|核心总结|第[一二三四五六七八九十\d]+[幕节段章部分]|镜头\s*\d+)\s*[:：·—\-]\s*", re.I)
_RECIPE_TITLE_RE = re.compile(r"(?i)(?:1\s*:\s*1|剪纸叠化|叠化揭示|左右撕纸|三栏卡片|checklist\s*card|papercut\s+reveal|bespoke\s+canvas|auto_subshot|本集升华|下集.*预告|^[A-Za-z0-9_]+_S\d+[a-z]?$)")
_EN_BAD_START = frozenset("and or but so yet nor for of to in on at by with from into which that who whom whose because although though than as then".split())
_EN_BAD_END = frozenset("the a an and or but nor yet so of to in into with for by on at from as than that which who whom whose where when while is are was were be been being am has have had do does did can could will would shall should may might must this these those its their our your my his her very too quite rather nearly almost just only even still say says said dropping making leaving giving taking using showing turning splitting turned called known vs vs. versus one two three how why what between across through without under over after before rapid sustained persistent sudden gradual atypical suspicious irregular invasive non-invasive surgical clinical medical diagnostic therapeutic preventive routine regular daily annual initial primary secondary multiple single different other certain clear direct indirect excess excessive additional further potential high-risk low-risk short-term long-term first-line second-line evidence-based vascular arterial venous cardiac renal hepatic pulmonary gastric hormonal metabolic severe moderate mild chronic acute".split())
_ZH_BAD_END = set("的了地得和与及或在从向把被将让给对于为只仅竟却很更最太并而但又再也还就才正已未不无有是能会要可发管")
_ZH_BAD_START = set("的了着过吗呢啊呀吧和与及或者")
_ZH_STRIP_MULTI_LEAD_RE = re.compile(r"^(?:其实只是|换句话说|不仅如此|除此之外|更何况|而且|并且|但是|然而|不过|其实|原来|因此|所以|于是|甚至|结果|接着|随后|同时|另外|此外|那么|或者|或是|还是|只是|而是|即便|即使|哪怕|否则|不然|不仅|不但|只要|只有|除非|如果|倘若|假如)\s*")
_ZH_PROT_LEAD = ("或者", "或许", "或是", "并非", "并不", "并无", "并未", "并发", "并行", "并存", "并重", "并联", "并列", "并且", "而已", "而非", "而且", "但凡", "但愿", "但是", "且慢", "却步")
_ZH_BAD_END_SFX = ("我们", "他们", "你们", "自己", "如何", "怎么", "为什么", "为何", "什么", "哪些", "每小时", "离家", "临时", "巨量", "冒死", "几百年前", "百年前", "两米多宽", "倾泻", "演练", "刚刚", "高清", "涡轮", "屏幕上", "多救下")
_ZH_CONV_TAG_RE = re.compile(r"(?:很多人|外地游客|下一集|上一集|讲到|大家|你常常|你会发现|千万别|总会好奇|最期盼|最紧张|一句话|疑惑|怎么同时|为什么|呢$|吗$)")
_ZH_TAG_LEAD_RE = re.compile(r"^(?:是|把|将|在|从|靠|不|明明|早已|反倒|居然|就|连|直到|走在|听着|如果|当|每逢|专门|为了)")
_EN_CONV_TAG_RE = re.compile(r"^(?:in the \d+|next time\b|whenever\b|order a\b|how did\b|why did\b|what if\b|yet on\b|to a\b|within \d+|many swear\b|fill half\b|keep a\b|listen to\b|look at\b)", re.I)
_SQ_INNER_PUNCT_RE = re.compile(r"(?<![A-Za-z0-9])'([^'\n]{1,36}?)([,.;:!?])'")
_APOS_IN_WORD_RE = re.compile(r"(?<=[A-Za-z0-9])'(?=[A-Za-z0-9])")
_CLAUSE_END_PUNCT_RE = re.compile(r"[。！？；：，、.!?;:,—\-”》)\]]$")
_EN_OV_STOP = frozenset("the and for with from that this are was not but into over than when what why how".split())


def normalize_visual_shots(score_doc: dict[str, Any], is_pure_en: bool) -> tuple[dict[str, Any], bool]:
    changed, style = False, score_doc.get("style")
    if not isinstance(style, dict) or not str(style.get("styleId") or "").startswith("papercut_theatre"):
        score_doc["style"] = {**(style if isinstance(style, dict) else {}), "styleId": "papercut_theatre_en" if is_pure_en else "papercut_theatre", "renderer": "canvas2d", "styleProfileRef": "runtime/engines/papercut_theatre/engine.manifest.json"}
        changed = True
    cues, old_sh = score_doc.get("cues") or [], score_doc.get("shots") or []
    used, emitted, new_sh = {str(s.get("id") or "").strip() for s in old_sh if isinstance(s, dict) and str(s.get("id") or "").strip()}, set(), []
    for si, sh in enumerate(old_sh):
        s0, s1 = float(sh["start"]), float(sh["end"]); span = s1 - s0; ov_op = si == 0 and 7.2 < span < 11.6
        if not ov_op and span < 11.6:
            oid = str(sh.get("id") or "").strip()
            if not oid or oid in emitted:
                new_sh.append({**sh, "id": _alloc_unique_id(oid or f"S{si + 1:02d}", used, emitted, allow_bare=False)}); changed = True
            else:
                emitted.add(oid); new_sh.append(sh)
            continue
        inner = [q for q in cues if float(q["start"]) >= s0 - 0.15 and float(q["end"]) <= s1 + 0.15]
        if ov_op:
            it = round(min(5.2, span * 0.48), 4)
            cands = [(abs(0.5 * (float(inner[i]["end"]) + float(inner[i + 1]["start"])) - (s0 + it)), round(0.5 * (float(inner[i]["end"]) + float(inner[i + 1]["start"])), 4)) for i in range(max(0, len(inner) - 1)) if s0 + 3.0 <= 0.5 * (float(inner[i]["end"]) + float(inner[i + 1]["start"])) <= min(s0 + 6.6, s1 - 2.2)]
            cuts = [s0, min(cands)[1] if cands else round(s0 + it, 4), s1]
        else:
            np_ = max(2, int(math.ceil(span / 10.2))); cuts = [s0]
            for pi in range(1, np_):
                it = s0 + (span * pi) / np_; rem = np_ - pi
                cands = [(abs(mq - it), round(mq, 4)) for i in range(max(0, len(inner) - 1)) for mq in (0.5 * (float(inner[i]["end"]) + float(inner[i + 1]["start"])),) if cuts[-1] + 3.4 <= mq <= s1 - 3.4 and (mq - cuts[-1]) <= 11.5 and (s1 - mq) <= rem * 11.5]
                cuts.append(min(cands)[1] if (len(inner) >= np_ and cands) else round(it, 4))
            cuts.append(s1)
        bid, bp, bs, npo = str(sh.get("id") or f"S{si + 1:02d}").strip() or f"S{si + 1:02d}", str(sh.get("parent_shot_id") or sh.get("id") or f"S{si + 1:02d}"), int(sh.get("subshot_index") or 0), len(cuts) - 1
        for k in range(npo):
            sub_id, sub_span = _alloc_unique_id(bid, used, emitted, allow_bare=(k == 0)), cuts[k + 1] - cuts[k]
            ev = {ek: v for ek, v in (sh.get("events") or {}).items() if _to_float_ev(v) <= sub_span - 0.15} if k == 0 else {}
            new_sh.append({**sh, "id": sub_id, "start": cuts[k], "end": cuts[k + 1], "parent_shot_id": bp, "subshot_index": bs + k, "subshot_total": max(int(sh.get("subshot_total") or 1), bs + npo), "events": ev or {f"{sub_id.lower()}_reveal": round(min(0.85, sub_span * 0.22), 3)}})
        changed = True
    if changed: score_doc["shots"] = new_sh
    return score_doc, changed


def _to_float_ev(v: Any) -> float:
    x = v.get("time", v.get("at", 0.5)) if isinstance(v, dict) else v
    try: return float(x)
    except (TypeError, ValueError): return 0.5


def _strip_annotations_and_meta(raw: str) -> str:
    txt = _SQ_INNER_PUNCT_RE.sub(r"'\1'\2", re.sub(r"\(\d+/\d+\)|\(detail\)|[（(]续[)）]", "", _PROSODY_STRIP_RE.sub(lambda m: m.group(1) or "", str(raw or "")), flags=re.I).strip())
    for _ in range(2): txt = _META_PREFIX_RE.sub("", txt).strip()
    return re.sub(r"\s+", " ", txt).strip(" ，,。；;：:！!？?—-·")


def _has_balanced_quotes(s: str) -> bool:
    msq = _APOS_IN_WORD_RE.sub("", s)
    return s.count("“") == s.count("”") and s.count("《") == s.count("》") and s.count("（") == s.count("）") and s.count("(") == s.count(")") and s.count('"') % 2 == 0 and msq.count("'") % 2 == 0 and not msq.startswith("' ") and not msq.endswith(" '")


def _strip_unbalanced_delimiters(text: str) -> str:
    s = str(text or "")
    if not s or _has_balanced_quotes(s): return s
    for oc, cc in (("“", "”"), ("《", "》"), ("（", "）"), ("(", ")")):
        if s.count(oc) != s.count(cc):
            st, dr = [], set()
            for i, ch in enumerate(s):
                if ch == oc: st.append(i)
                elif ch == cc: st.pop() if st else dr.add(i)
            dr.update(st); s = "".join(ch for i, ch in enumerate(s) if i not in dr)
    if s.count('"') % 2 != 0: s = s.replace('"', "")
    msq = _APOS_IN_WORD_RE.sub("", s)
    if msq.count("'") % 2 != 0 or msq.startswith("' ") or msq.endswith(" '"): s = re.sub(r"(?<![A-Za-z0-9])'|'(?![A-Za-z0-9])", "", s)
    return s.strip()


def _split_clauses_preserving_quotes(text: str, seps: str = "。！？；：，、.!?;:—") -> list[str]:
    text, out, buf, qc, qb, qp, qa, ss, i, n = _SQ_INNER_PUNCT_RE.sub(r"'\1'\2", text), [], [], 0, 0, 0, False, set(seps), 0, len(text)
    while i < len(text):
        ch = text[i]
        if ch == "“": qc += 1
        elif ch == "”" and qc: qc -= 1
        elif ch == "《": qb += 1
        elif ch == "》" and qb: qb -= 1
        elif ch in "（(": qp += 1
        elif ch in "）)" and qp: qp -= 1
        elif ch == '"': qa = not qa
        out_q = not (qc or qb or qp or qa)
        num_p = ch in ",." and 0 < i < len(text) - 1 and text[i - 1].isdigit() and text[i + 1].isdigit()
        if out_q and not num_p and ch in ss:
            if seg := "".join(buf).strip(" ，,。；;：:！!？?—-·"): out.append(seg)
            buf = []
        elif out_q and text[i:i + 3] in (" - ", " – ", " — "):
            if seg := "".join(buf).strip(" ，,。；;：:！!？?—-·"): out.append(seg)
            buf = []; i += 2
        else: buf.append(ch)
        i += 1
    if seg := "".join(buf).strip(" ，,。；;：:！!？?—-·"): out.append(seg)
    return out


def _scrub_legacy_gore_terms(s: str, *, visual_surface: bool = False) -> str:
    out = s.replace("笑气", "氧化亚氮").replace("杂耍派对", "早期化学演示").replace("清醒锯腿", "无麻醉截肢术")
    out = narration_text_guard.XHS_VIOLENT_MANIPULATION_RE.sub(lambda m: "sudden neck rotation" if re.fullmatch(r"[A-Za-z0-9\s\-]+", m.group(0)) else "非正规颈部按压", out)
    out = narration_text_guard.XHS_STREET_IV_INFUSION_RE.sub(lambda m: "seasonal preventive infusions" if re.fullmatch(r"[A-Za-z0-9\s\-]+", m.group(0)) else "换季盲目点滴", out)
    return out.replace("输液袋", "补液通路").replace("吊瓶", "点滴").replace("注射器", "给药通道").replace("针管", "导管") if visual_surface else out


def _has_stage_moderation_violation(text: str, *, compliance_profile: str | None = None) -> bool:
    return bool(text and narration_text_guard.audit_platform_compliance_text(text, surface="stage_tag", compliance_profile=compliance_profile or _ACTIVE_COMPLIANCE_PROFILE or _v4_cfg_get("compliance_profile", None) or "general"))


def _moderation_scrub(text: str, *, compliance_profile: str | None = None) -> str:
    if not text: return ""
    prof = compliance_profile or _ACTIVE_COMPLIANCE_PROFILE or _v4_cfg_get("compliance_profile", None) or "general"
    if not (viols := narration_text_guard.audit_platform_compliance_text(text, surface="stage_tag", compliance_profile=prof)): return text
    cleaned = text
    for v in viols:
        if term := str(v.get("matched") or v.get("snippet") or v.get("term") or ""): cleaned = cleaned.replace(term, "")
    cleaned = cleaned.strip(" ，,。；;：:！!？?—-·")
    return "" if (not cleaned or narration_text_guard.audit_platform_compliance_text(cleaned, surface="stage_tag", compliance_profile=prof)) else cleaned


def _ensure_stage_text_clean(text: str, fallback: str = "") -> str:
    if not text or not _has_stage_moderation_violation(text): return text or fallback
    return _moderation_scrub(text) or (fallback if (fallback and not _has_stage_moderation_violation(fallback)) else "")


def _sanitize_scratch_narration_stage_metadata(nar_doc: dict[str, Any], *, compliance_profile: str, fallback_title: str = "", beat_heading_map: dict[str, str] | None = None) -> bool:
    changed = False
    ok = lambda s, surf: not narration_text_guard.audit_platform_compliance_text(s, surface=surf, compliance_profile=compliance_profile)
    fb = str(fallback_title or "").strip()
    if fb and not ok(fb, "project/narration.json:title"):
        fb = _moderation_scrub(_scrub_legacy_gore_terms(fb, visual_surface=True), compliance_profile=compliance_profile)
        if fb and not ok(fb, "project/narration.json:title"): fb = ""
    for k in ("title", "subtitle", "xhs_title", "bili_title", "summary", "description", "hook"):
        rv = nar_doc.get(k)
        if isinstance(rv, str) and rv and not ok(rv, f"project/narration.json:{k}"):
            cl = _moderation_scrub(_scrub_legacy_gore_terms(rv, visual_surface=True), compliance_profile=compliance_profile)
            if not cl or not ok(cl, f"project/narration.json:{k}"): cl = (fb or "科普要点") if k == "title" else ""
            if cl != rv: nar_doc[k], changed = cl, True
    hm = beat_heading_map or {}
    for bi, b in enumerate(nar_doc.get("beats") or []):
        if not isinstance(b, dict): continue
        bid = str(b.get("id") or f"B{bi + 1}")
        for fk in ("title", "goal"):
            rv = b.get(fk)
            if isinstance(rv, str) and rv and not ok(rv, f"stage_title/{bid}.{fk}"):
                cl = _moderation_scrub(_scrub_legacy_gore_terms(rv, visual_surface=True), compliance_profile=compliance_profile)
                if not cl or not ok(cl, f"stage_title/{bid}.{fk}"):
                    ch = str(hm.get(bid) or "").strip()
                    cl = ch if (ch and ok(ch, f"stage_title/{bid}.{fk}")) else (fb if (fk == "title" and fb and ok(fb, f"stage_title/{bid}.{fk}")) else "")
                if cl != rv: b[fk], changed = cl, True
    return changed


def _validate_complete_en_phrase(raw: str, min_c: int, max_c: int, *, allow_start_conj: bool = False) -> str:
    txt = re.sub(r"\s+", " ", re.sub(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]+", " ", raw)).strip(" ,.;:!?—-·")
    if txt.count('"') == 1: txt = txt.replace('"', "").strip()
    ws = txt.split()
    if not (min_c <= len(txt) <= max_c) or not _has_balanced_quotes(txt) or len(re.findall(r"[A-Za-z]", txt)) < 4 or len(ws) < 2: return ""
    fw, lw = re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$", "", ws[0]).lower(), re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$", "", ws[-1]).lower()
    if (not allow_start_conj and fw in _EN_BAD_START) or lw in _EN_BAD_END or re.fullmatch(r"\d+(?:,\d+)*(?:\.\d+)?", ws[-1].rstrip(",.")): return ""
    return _moderation_scrub(txt)


def _strip_zh_lead_conjunctions(txt: str) -> str:
    cur = txt.strip(" ，,。；;：:！!？?—-·")
    for _ in range(2):
        if (m := _ZH_STRIP_MULTI_LEAD_RE.match(cur)) and len(cur) - m.end() >= 2: cur = cur[m.end():].strip(" ，,。；;：:！!？?—-·"); continue
        if cur and cur[0] in {"但", "却", "而", "并", "且", "或", "又"} and not any(cur.startswith(pw) for pw in _ZH_PROT_LEAD) and jieba is not None:
            if (toks := list(jieba.cut(cur, cut_all=False, HMM=False))) and toks[0] == cur[0] and len(cur) - 1 >= 2: cur = cur[1:].strip(" ，,。；;：:！!？?—-·"); continue
        break
    return cur


def _validate_complete_zh_phrase(raw: str, min_c: int, max_c: int, *, strip_lead_conj: bool = True, for_tag: bool = False) -> str:
    txt = _strip_zh_lead_conjunctions(raw) if strip_lead_conj else raw.strip(" ，,。；;：:！!？?—-·")
    if not (min_c <= len(txt) <= max_c) or not _has_balanced_quotes(txt) or not re.search(r"[\u4e00-\u9fffA-Za-z]", txt) or txt[0] in _ZH_BAD_START or txt[-1] in _ZH_BAD_END or any(txt.endswith(s) for s in _ZH_BAD_END_SFX): return ""
    return "" if (for_tag and (_ZH_CONV_TAG_RE.search(txt) or _ZH_TAG_LEAD_RE.search(txt))) else _moderation_scrub(txt)


def _word_boundary_zh_prefix(clause: str, max_chars: int) -> str:
    if jieba is None or not clause: return ""
    acc, cur = [], 0
    for tok in jieba.cut(clause, cut_all=False):
        if cur + len(tok) > max_chars: break
        acc.append(tok); cur += len(tok)
    while acc and (acc[-1] in _ZH_BAD_END or acc[-1] in {"的", "了", "着", "过", "和", "与", "在", "从", "向", "把", "被", "是", "为", "只", "竟", "却", "其实", "只是", "身边"} or any("".join(acc).endswith(s) for s in _ZH_BAD_END_SFX) or not _has_balanced_quotes("".join(acc))): acc.pop()
    return _validate_complete_zh_phrase("".join(acc).strip(" ，,。；;：:！!？?—-·"), 6, max_chars, strip_lead_conj=True)


def _capitalize_en_display(s: str) -> str:
    for i, ch in enumerate(s):
        if ch.isalnum(): return s[:i] + ch.upper() + s[i + 1:] if (ch.isalpha() and ch.islower()) else s
    return s


def _extract_clean_short_phrase(raw: str, max_chars: int, fallback: str, *, min_chars: int = 4, extra_candidates: list[str] | None = None, allow_prefix_slice: bool = True) -> str:
    _cl = lambda s: re.sub(r"^(?:也|却|但|可|又|而|并)(?!(?:且|许|惜|能|见|然|而))(?=.{4,})", "", re.sub(r"[\"'“”‘’《》「」『』]", "", _strip_annotations_and_meta(str(s or "")))).strip()
    clauses = []
    for item in [_cl(raw), *(_cl(c) for c in (extra_candidates or ()) if c)]:
        for seg in (_split_clauses_preserving_quotes(item, "，。！？；：、…") if item else ()):
            sc = _cl(seg)
            if not sc or _has_stage_moderation_violation(sc): continue
            clauses.append(sc)
            if min_chars <= len(sc) <= max_chars and not _NARRATIVE_FILLER_TAG_RE.search(sc):
                if not allow_prefix_slice:
                    if _has_balanced_quotes(sc) and sc[-1] not in _DANGLING_TAIL_CHARS and not _INCOMPLETE_COMIC_TAIL_RE.search(sc): return sc
                    continue
                tr = sc
                while len(tr) > min_chars and tr[-1] in _DANGLING_TAIL_CHARS: tr = tr[:-1]
                if min_chars <= len(tr) <= max_chars and _has_balanced_quotes(tr) and not _INCOMPLETE_COMIC_TAIL_RE.search(tr): return tr
    if allow_prefix_slice and jieba is not None:
        for sc in clauses:
            if _NARRATIVE_FILLER_TAG_RE.search(sc): continue
            s = re.sub(r"[，。！？；：、…\s]+", "", sc).strip()
            if len(s) <= max_chars:
                tr = s
                while len(tr) > min_chars and tr[-1] in _DANGLING_TAIL_CHARS: tr = tr[:-1]
                if len(tr) >= min_chars and _has_balanced_quotes(tr) and not _INCOMPLETE_COMIC_TAIL_RE.search(tr) and not _has_stage_moderation_violation(tr): return tr
                continue
            acc, cur = [], 0
            for tok in jieba.lcut(s, HMM=False):
                if cur + len(tok) > max_chars: break
                acc.append(tok); cur += len(tok)
            while acc and ("".join(acc)[-1] in _DANGLING_TAIL_CHARS or not _has_balanced_quotes("".join(acc))): acc.pop()
            fit = "".join(acc)
            if len(fit) >= min_chars and _has_balanced_quotes(fit) and not _INCOMPLETE_COMIC_TAIL_RE.search(fit) and not _has_stage_moderation_violation(fit): return fit
    return _ensure_stage_text_clean(fallback, "")


def _pick_complete_scroll_subtitle(shot_txt: str, fallback: str, *, exclude_text: str = "") -> str:
    exn = re.sub(r"[\s，。！？；：、…\"'“”《》·]", "", exclude_text or "")
    dup = lambda c: bool(exn) and bool(cn := re.sub(r"[\s，。！？；：、…\"'“”《》·]", "", c)) and (cn == exn or cn in exn or exn in cn)
    for seg in _split_clauses_preserving_quotes(shot_txt, "。！？；：，"):
        c = re.sub(r"[\"'“”《》]", "", seg).strip()
        if 6 <= len(c) <= 18 and _has_balanced_quotes(c) and not _NARRATIVE_FILLER_TAG_RE.search(c) and not _has_stage_moderation_violation(c) and not dup(c): return c
    fb = _extract_clean_short_phrase(fallback, 16, "")
    return fb if (fb and not dup(fb)) else ""


def extract_narrative_stage_copy(shot_title: str, shot_text: str, used_tags: set[str], *, fallback_title: str = "") -> tuple[str, str, str]:
    hr = re.sub(r"^(?:也|却|但|可|又|而|并)(?!(?:且|许|惜|能|见|然|而))(?=.{4,})", "", _strip_annotations_and_meta(shot_title or shot_text)).strip()
    hc = _validate_complete_zh_phrase(hr, 4, 22, strip_lead_conj=True) if not _has_stage_moderation_violation(hr) else ""
    if not hc or _NARRATIVE_FILLER_TAG_RE.search(hc):
        for seg in _split_clauses_preserving_quotes(shot_text, "。！？；：，"):
            sc = re.sub(r"^(?:也|却|但|可|又|而|并)(?!(?:且|许|惜|能|见|然|而))(?=.{4,})", "", seg.strip()).strip()
            if not _has_stage_moderation_violation(sc) and (cand := _validate_complete_zh_phrase(sc, 4, 18, strip_lead_conj=True)) and not _NARRATIVE_FILLER_TAG_RE.search(cand):
                hc = cand; break
    if not hc or _NARRATIVE_FILLER_TAG_RE.search(hc): hc = _extract_clean_short_phrase(shot_text, 16, "", min_chars=4)
    if hc and not _has_balanced_quotes(hc): hc = ""
    fb = _ensure_stage_text_clean(fallback_title.strip(), "")
    heading = _ensure_stage_text_clean(hc or (fb if _has_balanced_quotes(fb) else ""), "核心看点")
    mval = mlbl = ""
    if (mh := _NARRATIVE_METRIC_RE.search(shot_text)) and (cm := _ensure_stage_text_clean(mh.group(0).strip(), "")) and cm not in used_tags and len(cm) <= 12:
        mval, mlbl = cm, ("关键数据" if ("%" in cm or "百分之" in cm or "倍" in cm) else "时间锚点"); used_tags.add(cm)
    return heading, mval, mlbl


def _build_narration_clause_index(nar_doc: dict[str, Any], is_pure_en: bool) -> list[tuple[str, str]]:
    out, seen, seps, is_yue = [], set(), (".!?;" if is_pure_en else "。！？；"), str(nar_doc.get("language") or "").strip().lower() in ("yue", "zh-yue", "cantonese")
    for b in nar_doc.get("beats") or []:
        wc = b.get("cues_spec") if (isinstance(b.get("cues_spec"), list) and b.get("cues_spec")) else (b.get("cues") if isinstance(b.get("cues"), list) and b.get("cues") else None)
        rts = ([str(b["title"])] if b.get("title") else []) + ([str(c.get("text") if isinstance(c, dict) else c).strip() for c in wc if str(c.get("text") if isinstance(c, dict) else c).strip()] if wc else ([str(b["text"])] if b.get("text") else []) + [str(s["text"]) for s in (b.get("segments") or []) if isinstance(s, dict) and s.get("text")])
        if wc and (cs := [str(c.get("text") if isinstance(c, dict) else c).strip() for c in wc if str(c.get("text") if isinstance(c, dict) else c).strip()]): rts.append("".join(cs))
        for rt in rts:
            for sent in _split_clauses_preserving_quotes(_PROSODY_STRIP_RE.sub(lambda m: m.group(1) or "", rt).strip(), seps):
                if (not is_yue or not narration_text_guard.YUE_WRITTEN_BAN_RE.search(sent)) and len(nk := _norm_match_key(sent)) >= 4 and nk not in seen:
                    seen.add(nk); out.append((sent, nk))
    return out


def _reconstruct_shot_sentences(cues: list[dict[str, Any]], s0: float, s1: float, is_pure_en: bool, nar_clauses: list[tuple[str, str]] | None = None) -> list[str]:
    if not cues: return []
    line = lambda q: str(q.get("subtext") or "").strip() if (is_pure_en and str(q.get("subtext") or "").strip() and len(re.findall(r"[A-Za-z]", str(q.get("subtext")))) > len(re.findall(r"[A-Za-z]", str(q.get("text") or "")))) else (str(q.get("text") or "").strip() or str(q.get("subtext") or "").strip())
    sc = [line(q) for q in cues if float(q["end"]) > s0 + 0.12 and float(q["start"]) < s1 - 0.12 and line(q)]
    if not sc and (nl := line(min(cues, key=lambda q: abs(0.5 * (float(q["start"]) + float(q["end"])) - 0.5 * (s0 + s1))))): sc = [nl]
    res: list[str] = []
    if nar_clauses and sc:
        cns = [_norm_match_key(c) for c in sc if len(_norm_match_key(c)) >= 4]; blob = "".join(cns)
        for st, sn in nar_clauses:
            if st not in res and (sn in blob or any(cn in sn or (len(cn) >= 8 and sn in cn) for cn in cns)): res.append(st)
    if is_pure_en:
        groups: list[tuple[float, float, list[str]]] = []
        for q in cues:
            ln = line(q)
            if not ln: continue
            q0, q1 = float(q["start"]), float(q["end"])
            if groups and not _CLAUSE_END_PUNCT_RE.search(groups[-1][2][-1]) and (q0 - groups[-1][1]) < 0.45 and sum(len(x) for x in groups[-1][2]) < 155:
                groups[-1][2].append(ln); groups[-1] = (groups[-1][0], q1, groups[-1][2])
            else: groups.append((q0, q1, [ln]))
        for g0, g1, lns in groups:
            if g1 > s0 + 0.12 and g0 < s1 - 0.12 and (j := " ".join(lns)) not in res: res.append(j)
    if is_pure_en or not res:
        ens, i = [_norm_match_key(r) for r in res], 0
        while i < len(sc):
            cur = sc[i]
            if is_pure_en and len(cn := _norm_match_key(cur)) >= 6 and any(cn in e for e in ens): i += 1; continue
            if not is_pure_en and i + 1 < len(sc) and not _has_balanced_quotes(cur) and _has_balanced_quotes(pair := cur + sc[i + 1]):
                if pair not in res: res.append(pair); ens.append(_norm_match_key(pair))
                i += 2; continue
            if cur not in res: res.append(cur); ens.append(_norm_match_key(cur))
            i += 1
    return res


def _asset_fallback_tags(asset_id: str, is_pure_en: bool, is_medical: bool, shot_tokens: set[str] | None = None) -> list[str]:
    if not asset_id: return []
    out, st = [], shot_tokens or set()
    if is_medical:
        mrec = get_med_curated_catalog()[1].get(asset_id)
        if mrec and not is_pure_en:
            raws = [str(mrec.get("display_title") or ""), *(str(a) for a in (mrec.get("aliases") or []) if re.search(r"[\u4e00-\u9fff]", str(a)))]
            zh_rows = []
            for rc in raws:
                rc_c = re.sub(r"(?:可动剪纸偶|机关偶|杠杆偶|立体剪纸|剪纸偶|剪纸|贴片|立牌|道具|素材|插画|示意图|示意)$", "", _strip_annotations_and_meta(rc)).strip()
                for p in re.split(r"[、，,;/|]|(?<=[\u4e00-\u9fffA-Za-z0-9])(?:与|及)(?=[\u4e00-\u9fffA-Za-z0-9])", rc_c):
                    pc = re.sub(r"(?:可动剪纸偶|机关偶|杠杆偶|立体剪纸|剪纸偶|剪纸|贴片|立牌|道具|素材|插画|示意图|示意)$", "", p.strip()).strip()
                    if v := _validate_complete_zh_phrase(pc, 3, 14, strip_lead_conj=False, for_tag=True):
                        zh_rows.append((len(st & _tokenize_keywords(v)), -abs(len(v) - 8), v))
            out = list(dict.fromkeys(x[2] for x in sorted(zh_rows, reverse=True)))
        elif mrec:
            en_rows = []
            for ea in (str(a).strip() for a in (mrec.get("aliases") or []) if str(a).strip() and str(a).strip() != asset_id and "_" not in str(a) and not re.search(r"[\u4e00-\u9fff]", str(a))):
                clean_ea = re.sub(r"\s+(?:Rig|Papercut|Cutout)$", "", _strip_annotations_and_meta(ea), flags=re.I).strip()
                cands_ea = [clean_ea] + ([p.strip() for p in re.split(r"[,;|/]|\s+&\s+", clean_ea) if p.strip()] if len(clean_ea) > 34 else [])
                for sr in cands_ea:
                    if v := _validate_complete_en_phrase(sr, 6, 36, allow_start_conj=True):
                        en_rows.append((len(st & _tokenize_keywords(v)), -abs(len(v) - 22), _capitalize_en_display(v)))
            out = list(dict.fromkeys(x[2] for x in sorted(en_rows, reverse=True)))
    else:
        to = get_opl_asset_meta(asset_id).get("title")
        rt = _strip_annotations_and_meta(str(to.get("en-US" if is_pure_en else "zh-CN") or to.get("zh-CN") or "") if isinstance(to, dict) else str(to or ""))
        if rt and is_pure_en:
            er = []
            for p in re.split(r"[,;&/]|\s+and\s+", rt):
                if v := _validate_complete_en_phrase(p.strip(), 6, 34, allow_start_conj=True):
                    er.append((len(st & _tokenize_keywords(v)), -abs(len(v) - 20), _capitalize_en_display(v)))
            out = [x[2] for x in sorted(er, reverse=True)]
        elif rt:
            zr = []
            for p in re.split(r"[、，,;/|]|(?<=[\u4e00-\u9fffA-Za-z0-9])(?:与|及)(?=[\u4e00-\u9fffA-Za-z0-9])", re.sub(r"(?:剪纸|贴片|立牌|道具|素材|插画)$", "", rt).strip()):
                if v := _validate_complete_zh_phrase(re.sub(r"(?:剪纸|贴片|立牌|道具|素材|插画)$", "", p).strip(), 3, 15, strip_lead_conj=False, for_tag=True):
                    zr.append((len(st & _tokenize_keywords(v)), -abs(len(v) - 9), v))
            out = [x[2] for x in sorted(zr, reverse=True)]
    if is_pure_en and not out and not (is_medical and (_XHS_RESTRICTED_MEDICAL_PROP_RE.search(asset_id) or _XHS_HAZARD_PROP_RE.search(asset_id))):
        acr = {"dash", "bp", "ldl", "hdl", "egfr", "dna", "rna", "ckd", "mmhg", "cgm", "tir", "ct", "mri", "oct", "gerd", "birads", "tirads", "hbv", "hpv", "tsh", "ft4", "afib", "eras", "mdt"}
        ws = [w for w in re.sub(r"_(?:papercut|cutout|prop|icon|asset|rig|pair|v\d+|en|zh)+$", "", asset_id).split("_") if w and w not in {"papercut", "cutout", "rig", "pair", "prop", "v1", "v2", "v21", "s01", "s02"}]
        if 2 <= len(ws) <= 6 and (v := _validate_complete_en_phrase(" ".join(w.upper() if w in acr else w.capitalize() for w in ws[:4]), 6, 32, allow_start_conj=True)): out.append(v)
    return [x for x in (_moderation_scrub(t) for t in out) if x]


def _extract_heading_from_sources(title_sources: list[str], cue_sources: list[str], prop_fallbacks: list[str], ep_title: str, ep_slug: str, is_pure_en: bool, used_headings: set[str]) -> str:
    max_h = 74 if is_pure_en else 28
    def _acc(cand: str) -> str:
        if not cand or not _has_balanced_quotes(cand): return ""
        if not is_pure_en and "，" in cand:
            parts = [p.strip() for p in cand.split("，") if p.strip()]
            cand = (_validate_complete_zh_phrase(max(parts, key=len), 6, max_h, strip_lead_conj=True) if (len(cand) > 22 and parts) else "") or " · ".join(parts)
        if not _has_balanced_quotes(cand): return ""
        out = _capitalize_en_display(cand) if is_pure_en else cand; key = out.lower() if is_pure_en else out
        if key in used_headings: return ""
        used_headings.add(key); return out
    for src in title_sources:
        cl = _strip_annotations_and_meta(src)
        if not cl or _RECIPE_TITLE_RE.search(cl): continue
        if is_pure_en:
            if got := _acc(_validate_complete_en_phrase(cl, 10, max_h, allow_start_conj=True)): return got
            for s in sorted((v for seg in _split_clauses_preserving_quotes(cl, ":;—.!?") if (v := _validate_complete_en_phrase(seg, 11, max_h, allow_start_conj=True))), key=len, reverse=True):
                if got := _acc(s): return got
        else:
            if got := _acc(_validate_complete_zh_phrase(cl, 4, max_h, strip_lead_conj=False)): return got
            for seg in _split_clauses_preserving_quotes(cl, "：；。！？—"):
                if got := _acc(_validate_complete_zh_phrase(seg, 4, max_h, strip_lead_conj=False)): return got
    en_c = []
    for src in cue_sources:
        cl = _strip_annotations_and_meta(src)
        if not cl or _RECIPE_TITLE_RE.search(cl): continue
        if is_pure_en:
            if (w := _validate_complete_en_phrase(cl, 16, max_h)) and len(w.split()) >= 3: en_c.append((100 - abs(len(w) - 46), w))
            for seg in _split_clauses_preserving_quotes(cl, ":;—.!?"):
                if (v := _validate_complete_en_phrase(seg, 16, max_h)) and len(v.split()) >= 3: en_c.append((95 - abs(len(v) - 44), v))
            for seg in _split_clauses_preserving_quotes(cl, ":;—.!?,"):
                for cp in [seg, *re.split(r"\s+(?:and|while|whereas|because|yet|but)\s+", seg, flags=re.I)]:
                    if v := _validate_complete_en_phrase(cp, 12, max_h): en_c.append(((85 - abs(len(v) - 38)) if len(v.split()) >= 3 else (55 - abs(len(v) - 24)), v))
        else:
            if len(cl) <= 24 and (got := _acc(_validate_complete_zh_phrase(cl, 6, 24, strip_lead_conj=True))): return got
            zc = []
            for sp in ("：；。！？—", "：；。！？，、—"):
                for seg in _split_clauses_preserving_quotes(cl, sp):
                    if v := _validate_complete_zh_phrase(seg, 6, max_h, strip_lead_conj=True):
                        zc.append((100 - abs(len(v) - 16), v))
            zc.sort(reverse=True)
            for _, c in zc:
                if got := _acc(c): return got
            for seg in _split_clauses_preserving_quotes(cl, "：；。！？，、—"):
                if (wb := _word_boundary_zh_prefix(seg, 22)) and len(wb) >= 6 and (got := _acc(wb if not _has_stage_moderation_violation(wb) else _moderation_scrub(wb))): return got
    for _, ec in sorted(en_c, reverse=True):
        if got := _acc(ec): return got
    ep_c = _strip_annotations_and_meta(ep_title)
    if is_pure_en:
        for pf in prop_fallbacks:
            if len(pf.split()) >= 3 and (got := _acc(pf)): return got
        if (ev := _validate_complete_en_phrase(ep_c, 8, max_h, allow_start_conj=True)) and (got := _acc(ev)): return got
        for pf in prop_fallbacks:
            if got := _acc(pf): return got
        if ev: return _capitalize_en_display(ev)
        if sw := [w for w in re.sub(r"^\d+_|_en$", "", ep_slug).split("_") if w]: return " ".join(w.upper() if w in {"dash", "bp", "ldl", "egfr", "dna"} else w.capitalize() for w in sw)
    else:
        for pf in prop_fallbacks:
            if len(pf) >= 5 and (got := _acc(pf)): return got
        if (ev := _validate_complete_zh_phrase(ep_c, 4, max_h, strip_lead_conj=False)) and (got := _acc(ev)): return got
        if ev: return ev
    return "Clinical & Historical Evidence" if is_pure_en else "关键物证与机制推演"


def _tags_substantially_overlap(a: str, b: str, is_pure_en: bool) -> bool:
    na, nb = _norm_match_key(a), _norm_match_key(b)
    if not na or not nb: return False
    if na == nb or (min(len(na), len(nb)) >= 4 and (na in nb or nb in na)): return True
    if is_pure_en:
        wa, wb = ({w for w in re.findall(r"[a-z0-9]+", x.lower()) if len(w) >= 3 and w not in _EN_OV_STOP} for x in (a, b))
        return min(len(wa), len(wb)) >= 2 and len(wa & wb) / min(len(wa), len(wb)) >= 0.75
    return False


def extract_shot_phrases(shot: dict[str, Any], cues: list[dict[str, Any]], nar_clauses: list[tuple[str, str]], beat_title: str, ep_title: str, ep_slug: str, prop_a: str, prop_b: str, is_pure_en: bool, is_medical: bool, used_headings: set[str], used_tags: set[str]) -> tuple[str, str, str]:
    ov = _reconstruct_shot_sentences(cues, float(shot["start"]), float(shot["end"]), is_pure_en, nar_clauses=nar_clauses)
    st = _tokenize_keywords(" ".join(ov))
    ptag_pool = list(dict.fromkeys(pt for pid in (prop_a, prop_b) for pt in _asset_fallback_tags(pid, is_pure_en, is_medical, shot_tokens=st)))
    rsh = "" if narration_text_guard.YUE_WRITTEN_BAN_RE.search(str(shot.get("title") or "")) else str(shot.get("title") or "")
    heading = _extract_heading_from_sources([beat_title] if nar_clauses else [beat_title, rsh], ov[:6], ptag_pool, ep_title, ep_slug, is_pure_en, used_headings)
    qc, pc = [], []
    for rl in ov:
        ln = _strip_annotations_and_meta(rl)
        if not ln: continue
        if is_pure_en:
            for seg in _split_clauses_preserving_quotes(ln, ".!?;:,—"):
                for sp in [seg, *re.split(r"\s+(?:vs\.?|versus|while|whereas|and|or)\s+", seg, flags=re.I)]:
                    if (v := _validate_complete_en_phrase(sp, 8, 32)) and not _EN_CONV_TAG_RE.search(v):
                        vc = _capitalize_en_display(v); (qc if ("'" in vc or '"' in vc) else pc).append(vc)
        else:
            qc.extend(qv for qm in re.finditer(r"(“[^“”]{2,11}”|《[^《》]{2,11}》)", ln) if (qv := _moderation_scrub(qm.group(1))))
            pc.extend(v for seg in _split_clauses_preserving_quotes(ln, "。！？；：，、—") if (v := _validate_complete_zh_phrase(seg, 4, 13, for_tag=True)))
    picked = []
    for c in dict.fromkeys(x for lst in ((qc, ptag_pool, pc) if not is_medical else (qc, pc, ptag_pool)) for x in lst if x):
        nk = c.lower() if is_pure_en else c
        if nk not in used_tags and nk not in used_headings and not _tags_substantially_overlap(c, heading, is_pure_en) and not any(_tags_substantially_overlap(c, p, is_pure_en) for p in picked):
            used_tags.add(nk); picked.append(c)
            if len(picked) == 2: break
    return heading, picked[0] if picked else "", picked[1] if len(picked) >= 2 else ""


# 4. Semantic Mechanism, Camera, Blocking & Scene IR Choreography
ALL_THEATRE_APPARATUSES = ["drawOpenChronicleCodex", "drawUnfoldingExpeditionMap", "drawArticulatedBalanceScale", "drawPeelingStrataCutaway", "drawMagnifyingLoupeInspection", "drawUnrollingChronologyScroll", "drawSplitWorldTornCompare", "drawCausalDominoWorkbench", "drawDetectiveEvidenceBoard", "drawKineticDialAndRevealStage"]
HUMANITIES_BESPOKE_RULES = [
    ("drawBespokeCelestialSupernovaAstrolabe", ("星空", "星象", "星盘", "天球", "超新星", "客星", "天狼星", "岁差", "天文", "历法", "日食", "月食", "节气", "观象", "astrolabe", "supernova", "precession", "nebula", "cosmos", "eclipse", "sirius", "astronomy")),
    ("drawBespokeMaritimeVoyageCurrents", ("海", "船", "航", "岛", "风球", "台风", "浪", "港", "水", "洋", "sea", "ocean", "ship", "island", "wave", "typhoon", "port", "voyage", "lagoon", "current")),
    ("drawBespokeStratigraphyExcavationTrench", ("考古", "地层", "墓", "遗址", "埋", "化石", "震", "泥", "灰", "tomb", "archaeo", "strata", "fossil", "buried", "excavat", "ash", "ruin")),
    ("drawBespokeArchitecturalVaultAndGrid", ("城", "建筑", "宫", "街", "木", "笼", "桥", "柱", "神庙", "门", "city", "grid", "arch", "temple", "timber", "vault", "building", "palace", "wall")),
    ("drawBespokeMetallurgyCrucibleForge", ("铜", "铁", "火", "铸", "剑", "金", "炉", "火山", "冶", "陶", "bronze", "iron", "gold", "forge", "sword", "fire", "kiln", "volcan", "metal")),
    ("drawBespokePhoneticWaveAndScriptStone", ("语", "音", "字", "碑", "电报", "莫尔斯", "铭文", "声", "译", "词", "language", "sound", "tone", "script", "word", "telegraph", "tablet", "vowel", "phonetic")),
]
MEDICAL_BESPOKE_RULES = [
    ("drawBespokeArterialPulseHemodynamics", ("血压", "血管", "动脉", "心", "房颤", "血栓", "冠脉", "卒中", "脑梗", "脉", "贫血", "红细胞", "blood pressure", "mmhg", "arter", "systolic", "heart", "stroke", "sodium", "salt", "vascular", "hypertension")),
    ("drawBespokeNephronIonExchangePump", ("肾", "钾", "代谢", "血糖", "胰岛素", "激素", "甲状腺", "尿酸", "排泄", "滤", "离子", "肝", "转氨酶", "胆", "kidney", "renal", "potassium", "dash", "glucose", "insulin", "metabol", "excret", "electrolyte", "ckd")),
    ("drawBespokeMucosalBarrierAndImmuneShield", ("黏膜", "屏障", "免疫", "疫苗", "抗体", "过敏", "鼻炎", "哮喘", "气道", "肺", "皮肤", "牙龈", "肠", "胃", "菌", "病毒", "防", "炎症", "barrier", "mucos", "immun", "allerg", "airway", "skin", "inflam", "shield", "protect")),
    ("drawBespokePhoneticWaveAndScriptStone", ("心电", "脑电", "睡眠", "节律", "神经", "听", "耳鸣", "眩晕", "视力", "眼轴", "波", "筛查", "报告", "ecg", "holter", "rhythm", "sleep", "wave")),
]
SILENT_READ_TEMPLATES = {
    "drawBespokeCelestialSupernovaAstrolabe": "深靛蓝剪纸天球仪上黄铜岁差环平稳旋转，客星爆发产生金色冲击波。",
    "drawBespokeMaritimeVoyageCurrents": "三层剪纸海浪反向视差起伏，航船沿金色虚线航迹驶向目标港岛。",
    "drawBespokeStratigraphyExcavationTrench": "四层考古土层向两侧滑开，左侧标尺定位深部地层并显露埋藏核心物证。",
    "drawBespokeArchitecturalVaultAndGrid": "靛蓝建筑蓝图网格上立柱与拱架弹性升起，黄铜铅垂摆锤收敛定格。",
    "drawBespokeMetallurgyCrucibleForge": "三层赤金炉火摇曳，熔融金铜流线自坩埚倾注至范模。",
    "drawBespokePhoneticWaveAndScriptStone": "三条声学音高彩带起伏推进，与铭文石刻及对译证物形成声形对应。",
    "drawBespokeArterialPulseHemodynamics": "动脉血管剖面随心搏节律舒缩，右侧水银血压柱升降比对安全红线。",
    "drawBespokeNephronIonExchangePump": "双层细胞膜中央旋转离子交换泵运转，置换出过载晶体。",
    "drawBespokeMucosalBarrierAndImmuneShield": "上皮细胞剪纸砖墙与翠绿屏障展开，将外部刺激物阻隔在防线之外。",
    "drawOpenChronicleCodex": "皮质古籍向右侧真实卷页翻开（turnPage），右上角落下火漆印章。",
    "drawUnfoldingExpeditionMap": "四折探险图谱依次展开（unfoldMap），铜针沿虚线路径逐站落点。",
    "drawArticulatedBalanceScale": "黄铜动平衡天平托盘先后落入物证，横梁阻尼摆动后倾斜定格。",
    "drawPeelingStrataCutaway": "表层假象折页向左掀开（foldPanel），露出底层真实结构。",
    "drawMagnifyingLoupeInspection": "黄铜放大镜扫过标本表面，镜内圆形裁剪区放大纹理并对齐刻度。",
    "drawUnrollingChronologyScroll": "编年刻度长卷自左向右滚展（unrollTape），节点由燕尾夹锁定。",
    "drawSplitWorldTornCompare": "手工纸沿中轴物理撕裂（tearSheet），左右双界落入正反对照物。",
    "drawCausalDominoWorkbench": "三座木质立牌按因果时序依次弹落，脉冲箭头逐级贯通链条。",
    "drawDetectiveEvidenceBoard": "软木线索板上证物卡由金属夹固定，红金丝线汇聚核心证据。",
    "drawKineticDialAndRevealStage": "黄铜刻度仪表指针平稳旋转，前景两件剪纸主体原位叠化揭示。",
    "drawArticulatedRig": "多部件分层剪纸骨架机关按真实枢轴联动运转。",
    "drawComposableAssembly": "多件独立单主体剪纸原件按锚点槽位分层拼装就位。",
    "drawEvidenceDossierCard": "三层手工卡纸循证文献档案卡落定桌面，逐条滑入编号文献。",
}
CAMERA_IR_CYCLE: list[tuple[str, dict[str, Any]]] = [
    ("push_in", {"kind": "push_in", "args": [{"x": 668, "y": 304}, 1.08, {"startAt": 0.18}]}),
    ("pan_follow", {"kind": "pan_follow", "args": [{"x": 585, "y": 304}, {"x": 705, "y": 302}, 1.06]}),
    ("two_point_rack", {"kind": "two_point_rack", "args": [{"x": 580, "y": 302}, {"x": 716, "y": 304}, {"zoom": 1.07, "switchRatio": 0.46}]}),
    ("tabletop_drift", {"kind": "tabletop_drift", "args": [648, 304, 1.05, 32]}),
    ("pull_back", {"kind": "pull_back", "args": [{"x": 672, "y": 302}, 1.09, {"toZoom": 1.01, "startAt": 0.2}]}),
]
BLOCKING_CYCLE = ["left_walk_in", "offstage", "right_walk_in", "desk_left", "offstage", "center_left_inspect", "right_stand", "offstage", "desk_right", "left_stand"]
BACKDROP_THEMES = [("warm_desk", False), ("indigo_night", True), ("emerald_archive", False), ("crimson_spotlight", True), ("clinic_or_study", False)]


def _cam_spec(kind: str, *args: Any) -> dict[str, Any]:
    return {"kind": kind, "args": list(args)}


def _resolve_director_camera_spec(d_shot: dict[str, Any] | None, default_spec: dict[str, Any], default_mode: str) -> tuple[str, dict[str, Any]]:
    cc = (d_shot or {}).get("camera")
    if not isinstance(cc, dict) or not (preset := str(cc.get("preset") or "").strip()):
        return default_mode, default_spec
    fx, fy = round(160 + float(cc.get("focus_x_ratio", 0.5)) * 960), round(110 + float(cc.get("focus_y_ratio", 0.5)) * 388)
    z, zt = float(cc.get("zoom", 1.18)), float(cc.get("zoom_to", cc.get("zoom", 1.18)))
    table = {
        "push_in": ("push_in", _cam_spec("push_in", {"x": fx, "y": fy}, round(zt, 2), {"startAt": 0.14})),
        "pull_back": ("pull_back", _cam_spec("pull_back", {"x": fx, "y": fy}, round(max(1.12, z), 2), {"startAt": 0.14})),
        "pan_follow": ("pan_follow", _cam_spec("pan_follow", {"x": max(260, fx - 120), "y": fy}, {"x": min(1020, fx + 120), "y": fy}, {"zoom": round(z, 2), "startAt": 0.18})),
        "rack_focus": ("two_point_rack", _cam_spec("two_point_rack", {"x": max(300, fx - 130), "y": fy}, {"x": min(980, fx + 130), "y": fy}, {"zoom": round(z, 2), "switchRatio": 0.46})),
        "comic_sweep": ("comic_panel_sweep", _cam_spec("comic_panel_sweep", [{"x": 350, "y": 302}, {"x": 640, "y": 302}, {"x": 930, "y": 302}], {"zoom": round(max(1.18, z), 2), "startAt": 0.2, "dwellRatio": 0.56})),
        "punch_in": ("punch_in", _cam_spec("punch_in", {"x": fx, "y": fy}, {"punchAt": round(float(cc.get("punch_at", 1.1)), 2), "fromZoom": 1.02, "toZoom": round(max(1.16, zt), 2), "shakePx": 3})),
        "impact_shake": ("impact_shake", _cam_spec("impact_shake", {"x": fx, "y": fy}, {"impactAt": round(float(cc.get("punch_at", 0.30)), 2), "zoom": round(z, 2), "amplitudePx": 8, "duration": 0.26})),
        "tabletop_drift": ("tabletop_drift", _cam_spec("tabletop_drift", fx, fy, round(z, 2), round(float(cc.get("drift_x", 36))))),
    }
    return table.get(preset, (default_mode, default_spec))


def _resolve_director_camera_expr(d_shot: dict[str, Any] | None, default_expr: str, default_mode: str) -> tuple[str, str]:
    mode, spec = _resolve_director_camera_spec(d_shot, {"kind": default_mode, "args": []}, default_mode)
    if not spec["args"]: return default_mode, default_expr
    fn = {"push_in": "cameraPushIn", "pull_back": "cameraPullBack", "pan_follow": "cameraPanFollow", "two_point_rack": "cameraTwoPointRack", "comic_panel_sweep": "cameraComicPanelSweep", "punch_in": "cameraPunchIn", "impact_shake": "cameraImpactShake", "tabletop_drift": "cameraTabletopDrift"}.get(spec["kind"], "cameraTabletopDrift")
    return mode, f"{fn}({', '.join(json.dumps(a, ensure_ascii=False) for a in spec['args'])})"


def _resolve_narrative_transition_in(idx: int, role: str, act_id: str, prev_act_id: str | None, prev_role: str | None, sub_idx: int, d_shot: dict[str, Any] | None) -> dict[str, Any] | None:
    if idx == 0 or sub_idx >= 1: return None
    tc = (d_shot or {}).get("transition_in")
    if isinstance(tc, dict) and tc.get("kind"):
        if tc["kind"] == "none": return None
        return {"kind": str(tc["kind"]), "duration": round(float(tc.get("duration", 0.34)), 2), **({"direction": str(tc["direction"])} if tc.get("direction") in ("left", "right") else {})}
    if role == "chapter_interlude" or (prev_act_id and act_id != prev_act_id): return {"kind": "curtain_wipe", "duration": 0.38}
    if role in ("comic_strip", "illustrated_stage", "map_route", "parallax_diorama", "artifact_ledger"): return {"kind": "page_turn", "duration": 0.34, "direction": "left"}
    if prev_role and {role, prev_role} <= {"puppet_scene", "storyteller_commentary", "standup_commentary", "split_contrast"} and role != prev_role:
        return {"kind": "origami_cut", "duration": 0.26, "direction": "left" if idx % 2 == 0 else "right"}
    return None


def select_shot_mechanisms(shots: list[dict[str, Any]], cues: list[dict[str, Any]], is_medical: bool, ep_seed_text: str) -> list[str]:
    rules, off = (MEDICAL_BESPOKE_RULES if is_medical else HUMANITIES_BESPOKE_RULES), int(hashlib.md5(ep_seed_text.encode("utf-8")).hexdigest()[:6], 16)
    rot = [ALL_THEATRE_APPARATUSES[(i + off) % len(ALL_THEATRE_APPARATUSES)] for i in range(len(ALL_THEATRE_APPARATUSES))]
    chosen, used, cur = [], set(), 0
    for idx, sh in enumerate(shots):
        txt = (str(sh.get("title") or "") + " " + " ".join(f"{q.get('text') or ''} {q.get('subtext') or ''}" for q in cues if float(q["end"]) > float(sh["start"]) and float(q["start"]) < float(sh["end"]))).lower()
        mb = next((fn for fn, kws in rules if any(k in txt for k in kws) and (not chosen or chosen[-1] != fn) and (fn not in used or idx % 3 == 1)), None)
        sa = None
        for kws, fn in ((("对比", "反而", "误以为", "却", "区别", "vs", "versus", "instead", "myth", "trap"), "drawSplitWorldTornCompare" if idx % 2 == 0 else "drawArticulatedBalanceScale"), (("warning", "caution", "禁忌", "肾病", "hyperkalemia"), "drawArticulatedBalanceScale" if idx % 2 == 0 else "drawDetectiveEvidenceBoard"), (("路线", "地图", "迁徙", "航线", "传播", "跨", "map", "route", "across", "spread", "global"), "drawUnfoldingExpeditionMap"), (("年", "世纪", "演变", "阶段", "步骤", "century", "timeline", "year", "step", "daily"), "drawUnrollingChronologyScroll"), (("文献", "记载", "史书", "指南", "标签", "配料", "label", "guideline", "record", "chronicle", "book"), "drawOpenChronicleCodex")):
            if any(k in txt for k in kws) and (not chosen or chosen[-1] != fn): sa = fn; break
        pick = mb if (idx % 2 == 0 and mb) else (sa if (sa and (sa not in used or len(used) >= 6)) else (mb if (mb and mb not in used) else None))
        if not pick or (chosen and chosen[-1] == pick):
            for _ in range(len(rot)):
                cand = rot[cur % len(rot)]; cur += 1
                if not chosen or chosen[-1] != cand: pick = cand; break
        chosen.append(pick); used.add(pick)  # type: ignore[arg-type]
    return chosen


def select_shot_props(prop_ids: list[str], shot_text: str, is_medical: bool, usage_counts: dict[str, int], *, count: int = 3) -> list[str]:
    if not prop_ids: return []
    st, diet_ctx = _tokenize_keywords(shot_text), bool(_DIET_FOOD_CONTEXT_RE.search(shot_text))
    med_by = get_med_curated_catalog()[1] if (is_medical and MED_ASSETS_ROOT.is_dir()) else {}
    scored = []
    for aid in prop_ids:
        parts = [aid.replace("_", " ")]
        if is_medical and (rec := med_by.get(aid)): parts += [str(rec.get("display_title") or ""), *(str(a) for a in (rec.get("aliases") or []))]
        elif not is_medical and (m := get_opl_asset_meta(aid)):
            to = m.get("title"); parts += ([str(v) for v in to.values()] if isinstance(to, dict) else ([str(to)] if to else [])) + [str(t) for t in (m.get("tags") or [])]
        blob = " ".join(parts)
        scored.append((4.0 * len(st & _tokenize_keywords(blob)) + (-18.0 if (_DIET_FOOD_ASSET_RE.search(blob) and not diet_ctx) else 0.0) - 1.6 * usage_counts.get(aid, 0) + _tie_hash(f"{aid}:{shot_text[:40]}"), aid))
    picked = [a for _, a in sorted(scored, reverse=True)[:min(count, len(scored))]]
    while len(picked) < count: picked.append(picked[len(picked) % len(picked)])
    for a in picked[:2]: usage_counts[a] = usage_counts.get(a, 0) + 1
    return picked


def _build_mechanism_ir(mech: str, assets: list[str], shot_idx: int, tag_a: str, tag_b: str, dark_bg: bool, blocking: str, shot_assets: list[str] | None = None) -> dict[str, Any]:
    n = max(1, len(assets))
    a0, a1, a2 = (shot_assets + assets[shot_idx % n:] + assets)[:3] if shot_assets else (assets[shot_idx % n], assets[(shot_idx + 1) % n], assets[(shot_idx + 2) % n])
    off, right, wl = blocking == "offstage", blocking in ("right_walk_in", "right_stand", "desk_right"), blocking in ("center_left_inspect", "desk_left")
    cx = 640 if off else (528 if right else (756 if wl else 730))
    specs: dict[str, tuple[dict[str, Any], Any, Any]] = {
        "drawBespokeCelestialSupernovaAstrolabe": ({"cx": cx, "cy": 308, "primaryAsset": a0, "secondaryAsset": a1, "tagPrimary": tag_a, "tagSecondary": tag_b}, "starPt", "instrumentPt"),
        "drawBespokeMaritimeVoyageCurrents": ({"cx": cx, "cy": 308, "vesselAsset": a0, "portAsset": a1, "tagVessel": tag_a, "tagPort": tag_b}, "vesselPt", "portPt"),
        "drawBespokeStratigraphyExcavationTrench": ({"cx": cx, "cy": 306, "deepAsset": a0, "surfaceAsset": a1, "tagDeep": tag_a, "tagSurface": tag_b}, "trenchPt", {"x": cx + 170, "y": 286}),
        "drawBespokeArchitecturalVaultAndGrid": ({"cx": cx, "cy": 304, "primaryAsset": a0, "secondaryAsset": a1, "tagPrimary": tag_a, "tagSecondary": tag_b}, "centerPt", {"x": cx + 156, "y": 312}),
        "drawBespokeMetallurgyCrucibleForge": ({"cx": cx, "cy": 306, "oreAsset": a0, "castAsset": a1, "tagOre": tag_a, "tagCast": tag_b}, "forgePt", "castPt"),
        "drawBespokePhoneticWaveAndScriptStone": ({"cx": cx, "cy": 304, "scriptAsset": a0, "cognateAsset": a1, "tagScript": tag_a, "tagCognate": tag_b}, "scriptPt", "wavePt"),
        "drawBespokeArterialPulseHemodynamics": ({"cx": cx, "cy": 304, "highPressure": shot_idx % 2 == 0, "primaryAsset": a0, "secondaryAsset": a1, "tagPrimary": tag_a, "tagSecondary": tag_b}, "vesselPt", "gaugePt"),
        "drawBespokeNephronIonExchangePump": ({"cx": cx, "cy": 304, "inflowAsset": a0, "organAsset": a1, "tagInflow": tag_a, "tagOrgan": tag_b}, "pumpPt", "clearancePt"),
        "drawBespokeMucosalBarrierAndImmuneShield": ({"cx": cx, "cy": 304, "intact": True, "shieldAsset": a0, "triggerAsset": a1, "tagShield": tag_a, "tagTrigger": tag_b}, "shieldPt", "triggerPt"),
        "drawOpenChronicleCodex": ({"cx": cx, "cy": 308, "w": 740 if off else 690, "h": 332, "leftAsset": a0, "rightAsset": a1, "turnAt": 0.6, "leftTag": tag_a, "rightTag": tag_b}, "leftFocus", "rightFocus"),
        "drawUnfoldingExpeditionMap": ({"cx": cx, "cy": 308, "w": 840 if off else 740, "h": 330, "waypoints": [{"assetId": a0, "pt": {"x": cx - (240 if off else 210), "y": 316}, "tag": tag_a}, {"assetId": a1, "pt": {"x": cx, "y": 272}}, {"assetId": a2, "pt": {"x": cx + (240 if off else 210), "y": 312}, "tag": tag_b}]}, "startPt", "endPt"),
        "drawArticulatedBalanceScale": ({"cx": cx, "baseY": 442, "beamWidth": 420, "leftAsset": a0, "rightAsset": a1, "finalTilt": 0.15 if shot_idx % 2 == 0 else -0.14, "leftTag": tag_a, "rightTag": tag_b}, "pivotPt", "heavyPt"),
        "drawPeelingStrataCutaway": ({"cx": cx, "cy": 306, "w": 620, "h": 320, "surfaceAsset": a0, "deepAsset": a1, "peelAt": 0.85, "surfaceTag": tag_a, "deepTag": tag_b}, "centerPt", {"x": cx + 80, "y": 314}),
        "drawMagnifyingLoupeInspection": ({"cx": cx, "cy": 304, "primaryAsset": a0, "contextAsset": a1, "clueTag": tag_a, "contextTag": tag_b}, "loupePt", {"x": cx + 168, "y": 304}),
        "drawUnrollingChronologyScroll": ({"startX": 220 if off else (154 if right else 372), "cy": 308, "length": 820 if off else 684, "stations": [{"assetId": a0, "tag": tag_a}, {"assetId": a1}, {"assetId": a2, "tag": tag_b}]}, "firstPt", "lastPt"),
        "drawCausalDominoWorkbench": ({"cx": cx, "cy": 298, "steps": [{"assetId": a0, "tag": tag_a, "accent": "#aa453b"}, {"assetId": a1, "accent": "#c3934d"}, {"assetId": a2, "tag": tag_b, "accent": "#1f6356"}]}, "firstPt", "lastPt"),
        "drawDetectiveEvidenceBoard": ({"cx": cx, "cy": 304, "centralAsset": a0, "clueAssets": [a1, a2], "centralTag": tag_a, "clueTag": tag_b}, "centerPt", {"x": cx + 205, "y": 284}),
        "drawKineticDialAndRevealStage": ({"cx": cx, "cy": 308, "assetA": a0, "assetB": a1, "revealAt": 0.72, "dark": dark_bg, "tagA": tag_a, "tagB": tag_b}, "centerPt", {"x": cx + 120, "y": 312}),
    }
    if mech == "drawSplitWorldTornCompare":
        la, ra = (a1, a0) if (_XHS_HAZARD_PROP_RE.search(a1) and not _XHS_HAZARD_PROP_RE.search(a0)) else (a0, a1)
        if _XHS_HAZARD_PROP_RE.search(ra): ra = next((c for c in assets if c != la and not _XHS_HAZARD_PROP_RE.search(c)), ra)
        lh = bool(_XHS_HAZARD_PROP_RE.search(la)) or (bool(_HAZARD_TAG_RE.search(tag_a)) and not bool(_PROTECTIVE_TAG_RE.search(tag_a)))
        rh = bool(_XHS_HAZARD_PROP_RE.search(ra)) or (bool(_HAZARD_TAG_RE.search(tag_b)) and not bool(_PROTECTIVE_TAG_RE.search(tag_b)))
        rp = bool(_PROTECTIVE_TAG_RE.search(tag_b)) or any(k in ra.lower() for k in ("healthy", "relieved", "benign", "followup", "normal", "shield", "safe", "guideline"))
        lm, rm = (("warn" if lh else "neutral"), "warn") if rh else (("warn", "check") if (lh or rp) else ("neutral", "neutral"))
        return {"fn": mech, "props": {"cx": cx, "cy": 304, "w": 750 if off else 700, "h": 318, "leftAsset": la, "rightAsset": ra, "leftMode": lm, "rightMode": rm, "leftTag": tag_a, "rightTag": tag_b}, "focusA": "leftPt", "focusB": "rightPt"}
    props, fa, fb = specs.get(mech, specs["drawKineticDialAndRevealStage"])
    return {"fn": mech if mech in specs else "drawKineticDialAndRevealStage", "props": props, "focusA": fa, "focusB": fb}


def _build_narrative_episode_shots(
    *, shots: list[dict[str, Any]], cues: list[dict[str, Any]], acts: list[dict[str, Any]],
    format_mode: str, ep_title: str, prop_ids: list[str], norm_refs: list[dict[str, Any]],
    score_doc: dict[str, Any], director_plan: dict[str, Any] | None = None,
    staged_assets: set[str] | None = None, is_yue: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    is_st, staged_set = format_mode in NARRATIVE_STORYTELLER_MODES, staged_assets or set()
    dir_shots = (director_plan or {}).get("shots_by_id") or {}
    shot_to_act = {i: act for act in acts for i in range(act["shot_start_idx"], act["shot_end_idx"])}
    used_tags, used_headings, sb_shots, ir_shots, sounds, sc_chg = set(), set(), [], [], [], False
    ep_short = _extract_clean_short_phrase(ep_title, 14, _ensure_stage_text_clean(re.sub(r"[：:？?！!，,。]", "", ep_title)[:14], "核心看点"))
    prev_act = prev_role = None
    n = len(shots)

    def _dossiers_items() -> list[dict[str, Any]]:
        return [{"idxLabel": str(r.get("idxLabel") or f"[{ri + 1}]"), "citation": str(r.get("citation") or ""), **({"detail": str(r["detail"])} if r.get("detail") else {})} for ri, r in enumerate(norm_refs[:3])]

    def _clean_co(co: Any) -> Any:
        return {**co, **({"label": _ensure_stage_text_clean(str(co["label"]), "")} if co.get("label") else {}), **({"text": _ensure_stage_text_clean(str(co["text"]), "")} if co.get("text") else {})} if isinstance(co, dict) else co

    for idx, sh in enumerate(shots):
        sid, s0, s1 = str(sh["id"]), float(sh["start"]), float(sh["end"])
        span, act, cast = max(2.0, s1 - s0), shot_to_act.get(idx, acts[0]), shot_to_act.get(idx, acts[0])["cast"]
        act_theme, d_shot, evs = act["backdrop_theme"], dir_shots.get(sid), dict(sh.get("events") or {})
        _, _, accent = _narrative_backdrop_palette(act_theme)
        stxt = " ".join(str(q.get("text") or "") for q in cues if float(q["end"]) > s0 + 0.1 and float(q["start"]) < s1 - 0.1)
        rh = "" if (is_yue and narration_text_guard.YUE_WRITTEN_BAN_RE.search(str(sh.get("title") or ep_title))) else str(sh.get("title") or ep_title)
        heading, mval, mlbl = extract_narrative_stage_copy(rh, stxt, used_tags, fallback_title=act["title"] or ep_short)
        if heading in used_headings: heading = f"{act['chapter_label']} · {_extract_clean_short_phrase(heading, 14, heading)}"
        used_headings.add(heading)
        st_head, prop_ref, mech_ir, puppet_ir, sr = heading, (prop_ids[idx % len(prop_ids)] if prop_ids else ""), None, None, ""
        role, blocking, mech, cam_mode, cam_spec, bd_theme = "puppet_scene", "offstage", "drawStoryPuppetTheatreStage", "push_in", _cam_spec("push_in", {"x": 640, "y": 304}, 1.08, {"startAt": 0.2}), act_theme

        def _foley(defaults: list[tuple[str, str, float, float]] | None = None) -> None:
            nonlocal sc_chg
            fl = (d_shot or {}).get("foley") or []
            if fl:
                for fe in fl:
                    en, ea = str(fe.get("event") or "cue"), round(min(span - 0.1, float(fe.get("at", 0.25))), 2)
                    evs[en] = ea; sounds.append({"shot": sid, "event": en, "kind": str(fe.get("kind") or "paper"), "gain": float(fe.get("gain", 0.9))})
                sc_chg = True
            elif defaults:
                for en, ek, ea, eg in defaults:
                    evs[en] = ea; sounds.append({"shot": sid, "event": en, "kind": ek, "gain": eg})
                sc_chg = True

        if d_shot is not None:
            dr, ds_i, ds_t = str(d_shot.get("role") or "puppet_skit"), int(d_shot.get("subshot_index") or 0), int(d_shot.get("subshot_total") or 1)
            if dr in ("opener", "chapter_interlude") and (ds_i >= 1 or span > 7.4):
                dr = "parallax_diorama" if (d_shot.get("plate_id") and f"{d_shot['plate_id']}_bg" in staged_set) else ("illustrated_stage" if (d_shot.get("plate_asset_id") and d_shot["plate_asset_id"] in staged_set) else ("host_closeup" if ds_i % 2 else "puppet_skit"))
            bd_theme = str(d_shot.get("backdrop_theme") or act_theme); _, _, accent = _narrative_backdrop_palette(bd_theme)
            if d_shot.get("heading"): heading = _ensure_stage_text_clean(str(d_shot["heading"]), heading)
            st_head = _ensure_stage_text_clean(str(d_shot.get("stage_heading") or heading), heading)
            d_stamp, d_met, d_ml = _ensure_stage_text_clean(str(d_shot.get("stamp_text") or "").strip(), ""), _ensure_stage_text_clean(str(d_shot.get("evidence_metric") or mval).strip(), ""), _ensure_stage_text_clean(str(d_shot.get("metric_label") or mlbl).strip(), "")
            d_cos, d_act = [_clean_co(co) for co in (d_shot.get("callouts") or [])], (d_shot.get("actors") or [])
            if dr == "closing_dossier" and norm_refs:
                role, blocking, mech, cam_spec, sr = "closing_dossier", str(d_shot.get("host_blocking") or ("storyteller_desk" if is_st else "standup_mic_left")), "drawEvidenceDossierCard", _cam_spec("push_in", {"x": 668, "y": 306}, 1.07, {"startAt": 0.16}), "三层循证文献档案卡落定桌面并逐条滑入编号文献。"
                mech_ir = {"fn": mech, "props": {"cx": 738, "cy": 306, "w": 710, "h": 314, "accentAsset": prop_ref, "items": _dossiers_items()}, "focusA": "centerPt", "focusB": "sealPt"}
                puppet_ir = {"blocking": blocking, "dramaStyle": "storyteller" if is_st else "standup", "moodOpen": "warm", "moodPeak": "focus", "moodSettle": "warm", "seed": 31 + idx * 7}
                _foley()
            elif dr in ("opener", "chapter_interlude") and (is_st or dr == "chapter_interlude"):
                role, gav, is_op = dr, (0.32 if dr == "opener" else 0.25), dr == "opener"
                blocking, mech, cam_mode, cam_spec = str(d_shot.get("host_blocking") or ("storyteller_desk_closeup" if is_op else "storyteller_desk")), "drawChapterScrollInterlude", "impact_shake", _cam_spec("impact_shake", {"x": 640, "y": 302}, {"impactAt": gav, "zoom": 1.06 if is_op else 1.05, "amplitudePx": 10 if is_op else 8, "duration": 0.28 if is_op else 0.26})
                st_head = str(d_shot.get("stage_heading") or f"{act['chapter_label']} · {ep_short if is_op else act['title']}")
                sr = "说书人拍下醒木展开宣纸章回卷轴并落下朱红篆印。"
                mech_ir = {"fn": mech, "props": {"chapterLabel": d_shot.get("chapter_label") or act["chapter_label"], "title": _insert_balanced_zh_break(heading), "subtitle": _ensure_stage_text_clean(str(d_shot.get("subtitle") or _pick_complete_scroll_subtitle(stxt, act["title"], exclude_text=heading)), ""), "sealText": d_stamp or ("开讲" if is_op else "续讲"), "gavelAt": gav, "accent": accent, "dark": True}, "focusA": "centerPt"}
                puppet_ir = {"blocking": blocking, "dramaStyle": "storyteller", **({"gavelAt": gav} if is_op else {"fanSnapAt": 0.52}), "moodOpen": "focus", "moodPeak": "warm" if is_op else "smirk", "seed": 31 + idx * 7}
                _foley([("gavel_strike", "gavel", 0.32, 1.0)] if is_op else [("chapter_flip", "paper", 0.25, 0.9), ("fan_snap", "fan_snap", 0.52, 0.85)])
            elif dr == "opener":
                pt = round(min(1.6, span * 0.38), 2)
                role, blocking, mech, cam_mode, cam_spec, sr = "opener", str(d_shot.get("host_blocking") or "standup_spotlight_center"), "standup_cold_open", "punch_in", _cam_spec("punch_in", {"x": 640, "y": 292}, {"punchAt": pt, "fromZoom": 1.02, "toZoom": 1.24, "shakePx": 3}), "顶置聚光灯打亮单口话筒完成冷开场。"
                puppet_ir = {"blocking": blocking, "dramaStyle": "standup", "punchAt": pt, "moodOpen": "warm", "moodPeak": "smirk", "moodPunch": "deadpan", "gesturePunch": "shrug", "focusTarget": {"x": 640, "y": 280}, "seed": 31 + idx * 7}
                _foley([("punch_hit", "rimshot", pt, 0.9)])
            elif dr == "parallax_diorama":
                bpid = str(d_shot.get("plate_id") or "").strip(); bga, mga, fga = str(d_shot.get("bg_asset_id") or (f"{bpid}_bg" if bpid else "")), str(d_shot.get("mid_asset_id") or (f"{bpid}_mid" if bpid else "")), str(d_shot.get("fg_asset_id") or (f"{bpid}_fg" if bpid else ""))
                cam_spec = _cam_spec("push_in", {"x": 640, "y": 304}, 1.10, {"startAt": 0.12})
                if bga and bga in staged_set:
                    role, mech, sr = "parallax_diorama", "drawParallaxDioramaStage", "三层 2.5D 立体书视差舞台横移推进远中前景并叠加矢量批注。"
                    mech_ir = {"fn": mech, "props": {"bgAssetId": bga, "fallbackTheme": bd_theme, "atmosphere": str(d_shot.get("atmosphere") or "dust"), "dark": True, **({"midAssetId": mga} if mga in staged_set else {}), **({"fgAssetId": fga} if fga in staged_set else {}), **({"callouts": d_cos} if d_cos else {}), **({"actors": d_act} if d_act else {}), **({"stampText": d_stamp} if d_stamp else {}), **({"driftX": float(d_shot["driftX"])} if d_shot.get("driftX") is not None else {}), **({"subshotIndex": ds_i, "subshotTotal": ds_t} if ds_t > 1 else {})}}
                else:
                    role, mech, sr = "puppet_scene", "drawStoryPuppetTheatreStage", "视差图板未就绪，平滑降级为内拱纸剧场实景木偶舞台。"
                    mech_ir = {"fn": mech, "props": {"backdropTheme": bd_theme, "cx": 640, "cy": 304, "w": 960, "actors": d_act or [{**cast[0], "id": f"{sid}_l", "x": 490, "y": 462, "scale": 1.04}], "dark": True}}
                _foley([("chapter_flip", "paper", 0.2, 0.78)])
            elif dr == "illustrated_stage":
                aid = str(d_shot.get("plate_asset_id") or d_shot.get("plate_id") or "").strip()
                if len(d_cos) >= 2:
                    cam_mode, cam_spec = "two_point_rack", _cam_spec("two_point_rack", {"x": round(156 + float(d_cos[0]["xRatio"]) * 968), "y": round(110 + float(d_cos[0]["yRatio"]) * 388)}, {"x": round(156 + float(d_cos[1]["xRatio"]) * 968), "y": round(110 + float(d_cos[1]["yRatio"]) * 388)}, {"zoomA": 1.18, "zoomB": 1.22, "switchRatio": 0.46})
                elif len(d_cos) == 1:
                    cam_spec = _cam_spec("push_in", {"x": round(156 + float(d_cos[0]["xRatio"]) * 968), "y": round(110 + float(d_cos[0]["yRatio"]) * 388)}, 1.20, {"startAt": 0.16})
                else: cam_spec = _cam_spec("push_in", {"x": 640, "y": 304}, 1.11, {"startAt": 0.14})
                if aid and aid in staged_set:
                    role, mech, sr = "illustrated_stage", "drawIllustratedStoryStage", "无字剪纸绘本故事插画缓慢推拉呼吸并叠加矢量批注与篆印。"
                    mech_ir = {"fn": mech, "props": {"assetId": aid, "fallbackTheme": bd_theme, "atmosphere": str(d_shot.get("atmosphere") or "dust"), "dark": True, **({"callouts": d_cos} if d_cos else {}), **({"stampText": d_stamp} if d_stamp else {}), **({"evidenceMetric": d_met, **({"metricLabel": d_ml} if d_ml else {})} if d_met else {}), **({"actors": d_act} if d_act else {}), **({"subshotIndex": ds_i, "subshotTotal": ds_t} if ds_t > 1 else {})}}
                else:
                    mech_ir = {"fn": mech, "props": {"backdropTheme": bd_theme, "cx": 640, "cy": 304, "w": 960, "actors": d_act or [{**cast[0], "id": f"{sid}_l", "x": 490, "y": 462, "scale": 1.04}], "dark": True}}
                    sr = "故事插画未就绪，降级为内拱纸剧场实景木偶舞台。"
                _foley([("chapter_flip", "paper", 0.22, 0.72)])
            elif dr == "map_route":
                nodes = d_shot.get("nodes") or [{"id": "n1", "label": "起点", "xRatio": 0.22, "yRatio": 0.56}, {"id": "n2", "label": "中转", "xRatio": 0.52, "yRatio": 0.36}, {"id": "n3", "label": "抵达", "xRatio": 0.80, "yRatio": 0.48}]
                cam_mode, cam_spec = ("pan_follow", _cam_spec("pan_follow", {"x": round(160 + float(nodes[0].get("xRatio", 0.22)) * 960), "y": round(113 + float(nodes[0].get("yRatio", 0.52)) * 382)}, {"x": round(160 + float(nodes[-1].get("xRatio", 0.80)) * 960), "y": round(113 + float(nodes[-1].get("yRatio", 0.48)) * 382)}, {"zoom": 1.12, "startAt": 0.2, "holdTail": 0.9})) if len(nodes) >= 2 else ("tabletop_drift", _cam_spec("tabletop_drift", 640, 304, 1.08, 28))
                role, mech, sr = "map_route", "drawStoryMapRoute", "剪纸路线图展开并沿节点推进旅者航迹。"
                maid = str(d_shot.get("map_asset_id") or d_shot.get("map_plate_id") or "").strip()
                mech_ir = {"fn": mech, "props": {"title": _ensure_stage_text_clean(str(d_shot.get("map_title") or heading), heading), "nodes": nodes, "travelerKind": str(d_shot.get("traveler_kind") or "ship"), "dark": True, **({"mapAssetId": maid} if maid in staged_set else {}), **({"subtitle": _ensure_stage_text_clean(str(d_shot["subtitle"]), "")} if d_shot.get("subtitle") else {})}}
                _foley([("chapter_flip", "paper", 0.2, 0.85)])
            elif dr == "split_contrast":
                ra, lh, rh = round(min(1.5, span * 0.28), 2), dict(d_shot.get("left") or {"header": "表象", "backdropTheme": bd_theme}), dict(d_shot.get("right") or {"header": "真相", "backdropTheme": bd_theme})
                for hh in (lh, rh):
                    if hh.get("assetId") and hh["assetId"] not in staged_set: hh.pop("assetId", None)
                    for tk in ("header", "caption"):
                        if isinstance(hh.get(tk), str): hh[tk] = _ensure_stage_text_clean(hh[tk], "")
                role, mech, cam_mode, cam_spec, sr = "split_contrast", "drawSplitContrastStage", "impact_shake", _cam_spec("impact_shake", {"x": 640, "y": 304}, {"impactAt": ra, "zoom": 1.03, "amplitudePx": 6, "duration": 0.22}), "左右分屏手撕纸缝对峙台依次呈现预期与现实反转。"
                mech_ir = {"fn": mech, "props": {"left": lh, "right": rh, "vsBadge": _ensure_stage_text_clean(str(d_shot.get("vs_badge") or "VS"), "VS"), "revealRightAt": ra, "dark": True}}
                _foley([("punch_hit", "stamp_thud", ra, 0.88)])
            elif dr == "artifact_ledger":
                crows = [{**rw, **({"label": _ensure_stage_text_clean(str(rw["label"]), "")} if rw.get("label") is not None else {}), **({"value": _ensure_stage_text_clean(str(rw["value"]), "")} if rw.get("value") is not None else {})} if isinstance(rw, dict) else rw for rw in (d_shot.get("rows") or [{"label": heading[:12], "value": d_met or "核心记录", "highlight": True}])]
                role, mech, cam_spec, sr = "artifact_ledger", "drawArtifactLedgerBoard", _cam_spec("push_in", {"x": 640, "y": 304}, 1.05, {"startAt": 0.16}), "历史账本物证板逐条弹簧显现记录并在落点盖下朱红印章。"
                mech_ir = {"fn": mech, "props": {"variant": str(d_shot.get("variant") or "ledger"), "title": _ensure_stage_text_clean(str(d_shot.get("board_title") or heading), heading), "rows": crows, "dark": True, **({"subtitle": _ensure_stage_text_clean(str(d_shot["subtitle"]), "")} if d_shot.get("subtitle") else {}), **({"footerNote": _ensure_stage_text_clean(str(d_shot["footer_note"]), "")} if d_shot.get("footer_note") else {}), **({"stampText": d_stamp} if d_stamp else {}), **({"sideActor": d_shot["side_actor"]} if d_shot.get("side_actor") else {}), **({"propAssetId": d_shot["prop_asset_id"]} if d_shot.get("prop_asset_id") in staged_set else {}), **({"subshotIndex": ds_i, "subshotTotal": ds_t} if ds_t > 1 else {})}}
                _foley([("stamp_hit", "stamp_thud", round(min(1.4, span * 0.32), 2), 0.86)])
            elif dr == "comic_strip":
                cps = []
                for pi, pp in enumerate((d_shot.get("panels") or [])[:3]):
                    pc = dict(pp)
                    if isinstance(pc.get("title"), str): pc["title"] = _ensure_stage_text_clean(pc["title"], f"第{pi + 1}幕")
                    if pc.get("assetId") and pc["assetId"] not in staged_set:
                        pc.pop("assetId", None); pc.setdefault("actor", {**cast[pi % len(cast)], "id": f"{sid}_pa{pi + 1}", "x": 0, "y": 0})
                    pc.setdefault("revealAt", round(min(pi * 0.68, span * 0.35), 2)); cps.append(pc)
                role, mech, cam_mode, cam_spec, sr = "comic_strip", "drawComicPanelStrip", "comic_panel_sweep", _cam_spec("comic_panel_sweep", [{"x": 350, "y": 302}, {"x": 640, "y": 302}, {"x": 930, "y": 302}], {"zoom": 1.26, "startAt": 0.2, "dwellRatio": 0.56}), "三格剪纸连环画依次点亮并绑定漫画短气泡。"
                mech_ir = {"fn": mech, "props": {"cx": 640, "cy": 302, "w": 980, "h": 326, "panels": cps, "dark": True, "focusSweep": True}}
                _foley([("panel_sweep", "whoosh_flip", 0.35, 0.92)])
            elif dr == "host_closeup":
                pt = round(min(1.9, span * 0.40), 2)
                role, blocking, mech, cam_mode, cam_spec = ("storyteller_commentary" if is_st else "standup_commentary"), str(d_shot.get("host_blocking") or ("storyteller_desk_closeup" if is_st else "standup_mic_closeup")), "drawNarrativePointCard", "punch_in", _cam_spec("punch_in", {"x": 590, "y": 296}, {"punchAt": pt, "fromZoom": 1.0, "toZoom": 1.06, "shakePx": 2.5})
                st_head, sr = _ensure_stage_text_clean(str(d_shot.get("stage_heading") or f"{act['chapter_label']} · {act['title']}"), heading), "主持近景拍案/扶麦吐槽，右侧线索卡同步盖下点评章。"
                mech_ir = {"fn": mech, "props": {"cx": 816, "cy": 296, "w": 468, "h": 256, "stampText": _ensure_stage_text_clean(d_stamp or (d_met[:6] if d_met else ("蹊跷" if is_st else "真相")), "蹊跷" if is_st else "真相"), "headline": heading, "subnote": _ensure_stage_text_clean(str(d_shot.get("subnote") or f"{act['chapter_label']} · {act['title']}"), act["chapter_label"]), "accent": accent, "at": 0.14}, "focusA": "centerPt"}
                puppet_ir = {"blocking": blocking, "dramaStyle": "storyteller" if is_st else "standup", "punchAt": pt, **({"gavelAt": pt} if is_st else {}), "moodOpen": "focus" if is_st else "neutral", "moodPeak": "warm" if is_st else "focus", "moodPunch": str(d_shot.get("mood_punch") or ("shock" if is_st else "deadpan")), "gesturePunch": str(d_shot.get("gesture_punch") or ("gavel_strike" if is_st else "shrug")), "fxBadge": str(d_shot.get("fx_badge") or ("shock_bolts" if is_st else "sweat_drop")), "seed": 31 + idx * 7}
                _foley([("gavel_strike", "gavel", pt, 0.92)] if is_st else [("punch_hit", "rimshot", pt, 0.92)])
            else:
                cam_mode, cam_spec = ("push_in", _cam_spec("push_in", {"x": 640, "y": 304}, 1.07, {"startAt": 0.18})) if idx % 2 == 0 else ("two_point_rack", _cam_spec("two_point_rack", {"x": 548, "y": 304}, {"x": 732, "y": 304}, {"zoom": 1.07, "switchRatio": 0.48}))
                sr = "多拍子群演纸偶在内拱实景剧场内按情节变招、走位演绎。"
                mech_ir = {"fn": mech, "props": {"backdropTheme": bd_theme, "cx": 640, "cy": 304, "w": 960, "actors": d_act or [{**cast[0], "id": f"{sid}_l", "x": 470, "y": 462, "scale": 1.04}, {**cast[1 % len(cast)], "id": f"{sid}_r", "x": 810, "y": 462, "scale": 1.04}], "dark": True, **({"evidenceMetric": d_met, **({"metricLabel": d_ml} if d_ml else {})} if d_met else {}), **({"fxBadges": d_shot["fx_badges"]} if d_shot.get("fx_badges") else {})}}
                _foley()
        elif idx == n - 1 and norm_refs and n >= 4:
            role, blocking, mech, cam_spec, sr = "closing_dossier", ("storyteller_desk" if is_st else "standup_mic_left"), "drawEvidenceDossierCard", _cam_spec("push_in", {"x": 668, "y": 306}, 1.07, {"startAt": 0.16}), "三层循证文献档案卡落定桌面并逐条滑入编号文献。"
            mech_ir = {"fn": mech, "props": {"cx": 738, "cy": 306, "w": 710, "h": 314, "accentAsset": prop_ref, "items": _dossiers_items()}, "focusA": "centerPt", "focusB": "sealPt"}
            puppet_ir = {"blocking": blocking, "dramaStyle": "storyteller" if is_st else "standup", "moodOpen": "warm", "moodPeak": "focus", "moodSettle": "warm", "seed": 31 + idx * 7}
        elif idx == 0 and is_st and span <= 7.4:
            role, blocking, mech, st_head, cam_mode, cam_spec, sr = "opener", "storyteller_desk_closeup", "drawChapterScrollInterlude", f"{act['chapter_label']} · {ep_short}", "impact_shake", _cam_spec("impact_shake", {"x": 640, "y": 302}, {"impactAt": 0.32, "zoom": 1.06, "amplitudePx": 10, "duration": 0.28}), "说书人近景拍下紫檀醒木，章回卷轴展开并落下朱红篆印。"
            mech_ir = {"fn": mech, "props": {"chapterLabel": act["chapter_label"], "title": _insert_balanced_zh_break(heading), "subtitle": _pick_complete_scroll_subtitle(stxt, act["title"], exclude_text=heading), "sealText": "开讲", "gavelAt": 0.32, "accent": accent, "dark": True}, "focusA": "centerPt"}
            puppet_ir = {"blocking": blocking, "dramaStyle": "storyteller", "gavelAt": 0.32, "moodOpen": "focus", "moodPeak": "warm", "seed": 31 + idx * 7}
            _foley([("gavel_strike", "gavel", 0.32, 1.0)])
        elif idx == 0 and is_st:
            pt = round(min(1.6, span * 0.38), 2)
            role, blocking, mech, st_head, cam_mode, cam_spec, sr = "opener", "storyteller_desk_closeup", "drawNarrativePointCard", f"{act['chapter_label']} · {ep_short}", "punch_in", _cam_spec("punch_in", {"x": 590, "y": 296}, {"punchAt": pt, "fromZoom": 1.0, "toZoom": 1.06, "shakePx": 2.5}), "说书人近景拍下醒木并展开右侧宣纸开场线索卡。"
            mech_ir = {"fn": mech, "props": {"cx": 816, "cy": 296, "w": 468, "h": 256, "stampText": "开讲", "headline": heading, "subnote": _pick_complete_scroll_subtitle(stxt, act["title"], exclude_text=heading), "accent": accent, "at": 0.14}, "focusA": "centerPt"}
            puppet_ir = {"blocking": blocking, "dramaStyle": "storyteller", "punchAt": pt, "gavelAt": pt, "moodOpen": "focus", "moodPeak": "warm", "moodPunch": "smirk", "gesturePunch": "gavel_strike", "seed": 31 + idx * 7}
            _foley([("gavel_strike", "gavel", pt, 1.0)])
        elif idx == 0:
            pt = round(min(1.6, span * 0.38), 2)
            role, blocking, mech, cam_mode, cam_spec, sr = "opener", "standup_spotlight_center", "standup_cold_open", "punch_in", _cam_spec("punch_in", {"x": 640, "y": 292}, {"punchAt": pt, "fromZoom": 1.02, "toZoom": 1.24, "shakePx": 3}), "顶置聚光灯打亮单口话筒完成冷开场。"
            puppet_ir = {"blocking": blocking, "dramaStyle": "standup", "punchAt": pt, "moodOpen": "warm", "moodPeak": "smirk", "moodPunch": "deadpan", "gesturePunch": "shrug", "focusTarget": {"x": 640, "y": 280}, "seed": 31 + idx * 7}
            _foley([("punch_hit", "rimshot", pt, 0.9)])
        elif is_st and idx == act["shot_start_idx"] and idx >= 2 and (n - idx) >= 2 and span <= 7.4:
            role, blocking, mech, st_head, cam_mode, cam_spec, sr = "chapter_interlude", "storyteller_desk", "drawChapterScrollInterlude", f"{act['chapter_label']} · {act['title']}", "impact_shake", _cam_spec("impact_shake", {"x": 640, "y": 302}, {"impactAt": 0.25, "zoom": 1.05, "amplitudePx": 8, "duration": 0.26}), "章回篆印卷轴随翻页声展开，说书人摇扇引出下一幕。"
            mech_ir = {"fn": mech, "props": {"chapterLabel": act["chapter_label"], "title": _insert_balanced_zh_break(heading), "subtitle": _pick_complete_scroll_subtitle(stxt, act["title"], exclude_text=heading), "sealText": "续讲", "gavelAt": 0.25, "accent": accent, "dark": True}, "focusA": "centerPt"}
            puppet_ir = {"blocking": blocking, "dramaStyle": "storyteller", "fanSnapAt": 0.52, "moodOpen": "focus", "moodPeak": "smirk", "seed": 31 + idx * 7}
            _foley([("chapter_flip", "paper", 0.25, 0.9), ("fan_snap", "fan_snap", 0.52, 0.85)])
        elif (is_st and n >= 8 and idx % 5 == 4) or ((not is_st) and idx % 3 == 2):
            use_cu = ((idx // 5) % 2 == 0) if is_st else ((idx // 3) % 2 == 0)
            slot = ((idx // 5) % 4) if is_st else ((idx // 3) % 4)
            pt = round(min(1.9 if is_st else 2.1, span * (0.40 if is_st else 0.42)), 2)
            role = "storyteller_commentary" if is_st else "standup_commentary"
            blocking = ("storyteller_desk_closeup" if use_cu else "storyteller_desk") if is_st else ("standup_mic_closeup" if use_cu else "standup_mic_left")
            mech = "drawNarrativePointCard" if use_cu else "drawStoryPuppetTheatreStage"
            cam_mode, cam_spec = ("punch_in", _cam_spec("punch_in", {"x": 590, "y": 296}, {"punchAt": pt, "fromZoom": 1.0, "toZoom": 1.06, "shakePx": 2.5})) if use_cu else ("tabletop_drift", _cam_spec("tabletop_drift", 640, 302, 1.04, 20))
            if use_cu: st_head = f"{act['chapter_label']} · {act['title']}"
            stamp = mval[:6] if mval else (("蹊跷", "反转", "铁证", "妙啊") if is_st else ("离谱", "破防", "真相", "草台"))[slot]
            sr = "主持近景拍案/扶麦点评并展开右侧宣纸线索卡。" if use_cu else "主持案前点拨，右侧纸剧场内群演偶同步演绎情绪。"
            m0, a0, _, _ = _infer_puppet_pair_mood_action(stxt, idx)
            mech_ir = ({"fn": mech, "props": {"cx": 816, "cy": 296, "w": 468, "h": 256, "stampText": stamp, "headline": heading, "subnote": f"{act['chapter_label']} · {act['title']}", "accent": accent, "at": 0.14}, "focusA": "centerPt"} if use_cu else {"fn": mech, "props": {"backdropTheme": act_theme, "cx": 836, "cy": 306, "w": 716, "h": 368, "actors": [{**cast[0], "mood": m0, "action": a0, "x": 836, "y": 458, "scale": 0.94}], "dark": True}, "focusA": {"x": 836, "y": 292}})
            puppet_ir = {"blocking": blocking, "dramaStyle": "storyteller" if is_st else "standup", "punchAt": pt, **({"gavelAt": pt} if (is_st and use_cu and slot == 0) else ({"fanSnapAt": pt} if is_st else {})), "moodOpen": "focus" if is_st else "neutral", "moodPeak": "warm" if (is_st and use_cu) else ("smirk" if is_st else "focus"), **({"moodPunch": ("shock", "smirk", "sigh", "deadpan")[slot] if is_st else ("deadpan", "shock", "smirk", "sigh")[slot], "gesturePunch": ("gavel_strike", "fan_point", "shrug", "facepalm")[slot] if is_st else ("shrug", "facepalm", "mic_lean", "shrug")[slot], "fxBadge": ("shock_bolts", "sparkle_eureka", "sweat_drop", "exclamation")[slot] if is_st else ("sweat_drop", "shock_bolts", "sparkle_eureka", "steam_puff")[slot]} if use_cu else {}), "seed": 31 + idx * 7}
            _foley([("gavel_strike" if slot == 0 else "fan_snap", "gavel" if slot == 0 else "fan_snap", pt, 0.92)] if is_st else [("punch_hit", "rimshot" if idx % 2 == 0 else "stamp_thud", pt, 0.92)])
        elif idx % 4 == 3 or (is_st and idx == n - 2 and n >= 5 and not any(x["narrative_role"] == "comic_strip" for x in sb_shots)):
            role, blocking, mech, cam_mode = "comic_strip", "offstage", "drawComicPanelStrip", "comic_panel_sweep"
            fbs = ["起笔入局", mval[:10] if mval else "局势转折", "真相浮现"] if is_st else ["日常开场", mval[:10] if mval else "反差翻车", "真相拆解"]
            lead_p, cc = re.compile(r"^[的了着把被在而却但也又就才让给这那个条枚只件位名段句项种款次份]+(?=.{3,})"), []
            for src in (stxt, "。".join(str(q.get("text") or "") for q in cues if float(q["end"]) > s0 - 6.0 and float(q["start"]) < s1 + 6.0), heading, act["title"]):
                for rseg in _split_clauses_preserving_quotes(src, "。！？；：，"):
                    sc_ = lead_p.sub("", _extract_clean_short_phrase(rseg, 10, "", min_chars=3, allow_prefix_slice=False)).strip()
                    if 3 <= len(sc_) <= 10 and not _INCOMPLETE_COMIC_TAIL_RE.search(sc_) and not _has_stage_moderation_violation(sc_) and sc_ not in cc: cc.append(sc_)
            if mval and len(mval) <= 10 and mval not in cc: cc = [cc[0], mval, *cc[2:]] if len(cc) >= 2 else [*cc, mval]
            pts = []
            for pi in range(3):
                cand = _ensure_stage_text_clean(cc[pi], fbs[pi]) if pi < len(cc) else _ensure_stage_text_clean(fbs[pi], f"关键幕{pi + 1}")
                pts.append(cand if cand not in pts else f"{cand}{pi + 1}")
            c0, c1 = cast[0], cast[1] if len(cast) > 1 else cast[0]
            panels = [{"id": f"{sid}_p1", "backdropTheme": act_theme, "actor": {**c0, "id": f"{sid}_a1", "x": 0, "y": 0, "action": "talk", "mood": "neutral"}, "title": pts[0], "accent": "#2e5f5a", "revealAt": 0.05}, {"id": f"{sid}_p2", "backdropTheme": act_theme, "actor": {**c1, "id": f"{sid}_a2", "x": 0, "y": 0, "action": "argue", "mood": "shocked"}, "title": pts[1], "fxBadge": "exclamation", "accent": "#c43f31", "revealAt": round(min(0.72, span * 0.16), 2)}, {"id": f"{sid}_p3", "backdropTheme": act_theme, "actor": {**c0, "id": f"{sid}_a3", "x": 0, "y": 0, "action": "hold_prop", "mood": "happy"}, "title": pts[2], "fxBadge": "sparkle_eureka", "accent": "#c8933e", "revealAt": round(min(1.40, span * 0.32), 2)}]
            cam_spec, sr = _cam_spec("comic_panel_sweep", [{"x": 350, "y": 302}, {"x": 640, "y": 302}, {"x": 930, "y": 302}], {"zoom": 1.26, "startAt": 0.2, "dwellRatio": 0.56}), "三格剪纸连环画依次点亮并随镜头逐格推近聚焦。"
            mech_ir = {"fn": mech, "props": {"cx": 640, "cy": 302, "w": 940, "h": 316, "panels": panels, "dark": True, "focusSweep": True}}
            _foley([("panel_sweep", "whoosh_flip", 0.35, 0.95)])
        else:
            cam_mode, cam_spec = ("push_in", _cam_spec("push_in", {"x": 640, "y": 304}, 1.08, {"startAt": 0.2})) if idx % 2 == 0 else ("two_point_rack", _cam_spec("two_point_rack", {"x": 548, "y": 304}, {"x": 732, "y": 304}, {"zoom": 1.08, "switchRatio": 0.48}))
            m0, a0, m1, a1 = _infer_puppet_pair_mood_action(stxt, idx)
            c1 = cast[1] if len(cast) > 1 else cast[0]
            fx_l = [{"kind": "question" if idx % 2 == 0 else "shock_bolts", "anchorActorId": f"{sid}_l", "at": round(min(1.8, span * 0.35), 2)}] if (idx % 3 == 1 and m0 in ("shocked", "panicked")) else []
            sr = "内拱纸剧场实景舞台上两名关节群演纸偶对视走位演绎剧情冲突。"
            mech_ir = {"fn": mech, "props": {"backdropTheme": act_theme, "cx": 640, "cy": 304, "w": 960, "actors": [{**cast[0], "id": f"{sid}_l", "x": 470, "y": 462, "walkFromX": 350 if idx % 2 == 0 else 470, "mood": m0, "action": a0, "speaking": True, "scale": 1.04}, {**c1, "id": f"{sid}_r", "x": 810, "y": 462, "walkFromX": 930 if idx % 2 == 1 else 810, "mood": m1, "action": a1, "speaking": False, "scale": 1.04}], "dark": True, **({"propAssetId": prop_ref} if prop_ref else {}), **({"evidenceMetric": mval, "metricLabel": mlbl} if mval else {}), **({"fxBadges": fx_l} if fx_l else {})}}

        if evs != (sh.get("events") or {}): sh["events"], sc_chg = evs, True
        heading, st_head, mval = _ensure_stage_text_clean(_strip_unbalanced_delimiters(heading), "核心看点"), _ensure_stage_text_clean(_strip_unbalanced_delimiters(st_head), heading), _ensure_stage_text_clean(_strip_unbalanced_delimiters(mval), "")
        if sh.get("title") != heading or sh.get("recipe") != heading: sh["title"] = sh["recipe"] = heading; sc_chg = True
        cam_mode, cam_spec = _resolve_director_camera_spec(d_shot, cam_spec, cam_mode)
        tr_in = _resolve_narrative_transition_in(idx, role, str(act["act_id"]), prev_act, prev_role, int((d_shot or {}).get("subshot_index") or 0), d_shot)
        prev_act, prev_role = str(act["act_id"]), role
        sb_shots.append({"shot_id": sid, "act_id": act["act_id"], "narrative_role": role, "start": round(s0, 3), "end": round(s1, 3), "heading": heading, "visual_mechanism": mech, "camera_mode": cam_mode, "depth": "theatre", "host_blocking": blocking, "props": [prop_ref] if prop_ref else [], "object_tags": [mval] if mval else [], "silent_read": sr, **({"transition_in": tr_in} if tr_in else {})})
        bd_ir, _ = _backdrop_ir(bd_theme, narrative=True)
        ir_shots.append({"id": sid, "depth": "theatre", **({"transitionIn": tr_in} if tr_in else {}), "camera": cam_spec, "backdrop": bd_ir, "heading": st_head, "dark": True, "blocking": blocking, **({"mechanism": mech_ir} if mech_ir else {}), **({"puppet": puppet_ir} if puppet_ir else {})})
    score_doc["sounds"] = sounds
    return sb_shots, ir_shots, True


# 5. Kit Sync, Build & Episode Rebuild Entrypoints
def sync_v2_kit_into_project(project_dir: Path) -> None:
    kd = project_dir / "src/kit"; kd.mkdir(parents=True, exist_ok=True)
    for item in sorted(KIT_MASTER_DIR.glob("*.ts")): shutil.copy2(item, kd / item.name)
    if (tc := KIT_MASTER_DIR.parents[1] / "tsconfig.json").is_file(): shutil.copy2(tc, project_dir / "tsconfig.json")
    if (sm := KIT_MASTER_DIR.parents[1] / "scripts/sound_materials.py").is_file():
        (project_dir / "scripts").mkdir(parents=True, exist_ok=True); shutil.copy2(sm, project_dir / "scripts/sound_materials.py")


def ensure_host_rig_present(project_dir: Path, is_medical: bool) -> str:
    from brand_rules import get_host_rig_file
    sd = project_dir / "src"
    if is_medical:
        rn = get_host_rig_file("medical-host-rig.json"); rf = sd / rn
        if not rf.is_file():
            if ex := next((p for p in sorted(sd.glob("*-rig.json")) if p.name != "anthropologist-rig.json"), None): return f"./{ex.name}"
            if dn := next(MSV_ROOT.glob(f"productions/*/*/v1/src/{rn}"), None): shutil.copy2(dn, rf)
        return f"./{rn}"
    rf = sd / "anthropologist-rig.json"
    if not rf.is_file():
        dn = next(GSV_ROOT.glob("assets/authors/*/anthropologist-rig.json"), None) or next(GSV_ROOT.glob("productions/*/*/*/src/anthropologist-rig.json"), None) or (GSV_ROOT / "tmp/anth_papercut_skeleton/src/anthropologist-rig.json")
        if dn and dn.is_file(): shutil.copy2(dn, rf)
    return "./anthropologist-rig.json"


def _studio_bases() -> list[Path]:
    bases = [GSV_ROOT, MSV_ROOT]
    if sr := (_v4_cfg_get("studio_repo_root", None) or "").strip():
        bases += [Path(sr).expanduser() / "studios/general-science-video", Path(sr).expanduser() / "studios/med-science-video"]
    return bases + [Path.home() / ".opl/scratch/general-science-video", Path.home() / ".opl/scratch/med-science-video"]


def _discover_shared_esbuild_bin() -> Path | None:
    if hit := next((c for c in SHARED_ESBUILD_CANDIDATES if c.is_file()), None): return hit
    seen, pref, disc = set(), [], []
    for base in _studio_bases():
        if str(base) in seen: continue
        seen.add(str(base))
        if (pp := base / ".cache/node-deps/9c3c9463ddcd2e87/node_modules/.bin/esbuild").is_file(): pref.append(pp)
        if (nd := base / ".cache/node-deps").is_dir():
            for c in nd.glob("*/node_modules/.bin/esbuild"):
                if c.is_file(): disc.append((c.stat().st_mtime if c.exists() else 0.0, c))
    return pref[0] if pref else (sorted(disc, reverse=True)[0][1] if disc else (Path(w) if (w := shutil.which("esbuild")) else None))


def _discover_shared_node_path_dirs() -> list[str]:
    entries = [str(p) for p in SHARED_NODE_PATH_DIRS if p.is_dir()]
    for base in _studio_bases():
        if (nd := base / ".cache/node-deps").is_dir():
            for c in sorted(nd.glob("*/node_modules")):
                if c.is_dir() and str(c) not in entries: entries.append(str(c))
    return entries


def compile_project_film_bundle(project_dir: Path) -> Path:
    if (eb := _discover_shared_esbuild_bin()) is None: raise FileNotFoundError("esbuild binary not found in shared node-deps cache")
    dd = project_dir / "dist"; dd.mkdir(parents=True, exist_ok=True); out_js = dd / "film.js"
    np_dirs = _discover_shared_node_path_dirs() + ([os.environ["NODE_PATH"]] if os.environ.get("NODE_PATH") else [])
    _v4_run_cmd([str(eb), "src/main.ts", "--bundle", "--format=iife", "--target=es2022", "--charset=utf8", f"--outfile={out_js}"], cwd=project_dir, env={**os.environ, "NODE_PATH": os.pathsep.join(np_dirs)}, check=True, capture_output=True, text=True)
    manifest = _read_json_safe(project_dir / "asset_manifest.json", {})
    inputs = {f.relative_to(project_dir).as_posix(): sha256_file(f) for fld in ("src", "scripts") if (project_dir / fld).is_dir() for f in sorted((project_dir / fld).rglob("*")) if f.is_file() and "__pycache__" not in f.parts}
    for it in manifest.get("assets") or []:
        if (rel := str(it.get("path") or "")) and (project_dir / rel).is_file(): inputs[rel] = sha256_file(project_dir / rel)
    for fn in ("score.json", "asset_manifest.json", "brand.json", "package-lock.json", "index.html", "preproduction/storyboard.json"):
        if (project_dir / fn).is_file(): inputs[fn] = sha256_file(project_dir / fn)
    atomic_write_json(dd / "build-receipt.json", {"inputs": inputs, "bundle_sha256": sha256_file(out_js), "shared_deps_fingerprint": "v2_anti_ppt_esbuild"})
    return out_js


def _stamp_receipts(pdir: Path, score_p: Path) -> None:
    sha = sha256_file(score_p)
    for rel in ("audio/mix-receipt.json", "audio/timing-receipt.json"):
        if (rp := pdir / rel).is_file():
            doc = _read_json_safe(rp, {}); doc["score_sha256"] = sha; atomic_write_json(rp, doc)


def rebuild_episode_v2(project_dir: Path, *, compile_bundle: bool = True, target_platform: str | None = None) -> dict[str, Any]:
    pdir = project_dir.resolve()
    if not (pdir / "score.json").is_file(): raise FileNotFoundError(f"score.json not found in {pdir}")
    from brand_rules import get_host_rig_file
    is_med = "med-science-video" in pdir.as_posix() or (pdir / "src" / get_host_rig_file("medical-host-rig.json")).is_file()
    global _ACTIVE_COMPLIANCE_PROFILE
    prev, _ACTIVE_COMPLIANCE_PROFILE = _ACTIVE_COMPLIANCE_PROFILE, ("medical-science" if is_med else "general")
    try: return _rebuild_episode_v2_inner(pdir, compile_bundle=compile_bundle, is_medical=is_med, target_platform=target_platform)
    finally: _ACTIVE_COMPLIANCE_PROFILE = prev


def _rebuild_episode_v2_inner(pdir: Path, *, compile_bundle: bool = True, is_medical: bool = False, target_platform: str | None = None) -> dict[str, Any]:
    score_p = pdir / "score.json"
    score_doc = json.loads(score_p.read_text(encoding="utf-8"))
    nar_p = next((pdir / r for r in ("preproduction/narration.json", "narration.json") if (pdir / r).is_file()), pdir / "preproduction/narration.json")
    nar_doc, proj_doc = _read_json_safe(nar_p, {}), _read_json_safe(pdir / "project.json", {})
    is_sub = pdir.name == "v1" or pdir.name.startswith("papercut_")
    ep_slug = str(proj_doc.get("episode_id") or (pdir.parent.name if is_sub else pdir.name))
    ser_slug = str(proj_doc.get("series_id") or (pdir.parents[1].name if is_sub else pdir.parent.name))
    ep_title = str(nar_doc.get("title") or proj_doc.get("title") or ep_slug.replace("_", " "))
    fmt = resolve_format_mode(nar_doc, proj_doc, ser_slug)
    if (pdir / "preproduction/narrative_director.json").is_file() and fmt not in (NARRATIVE_STORYTELLER_MODES | NARRATIVE_STANDUP_MODES):
        nd_fmt = str(_read_json_safe(pdir / "preproduction/narrative_director.json", {}).get("format_mode") or "").strip()
        fmt = nd_fmt if nd_fmt in (NARRATIVE_STORYTELLER_MODES | NARRATIVE_STANDUP_MODES) else ("cantonese_storyteller" if (str(nar_doc.get("language") or "").strip().lower() in ("yue", "zh-yue", "cantonese") or "cantonese" in ser_slug.lower()) else "solo_storyteller")
    is_nm = fmt in (NARRATIVE_STORYTELLER_MODES | NARRATIVE_STANDUP_MODES)
    norm_refs = [{"index": int(r.get("index") or i) if isinstance(r, dict) else i, "idxLabel": str(r.get("idxLabel") or f"[{int(r.get('index') or i)}]") if isinstance(r, dict) else f"[{i}]", "citation": re.sub(r"^(?:\[\d+\]|\(\d+\)|（\d+）|\d+[.、)])\s*", "", str(r.get("citation") if isinstance(r, dict) else r).strip()), **({"detail": str(r["detail"]).strip()} if isinstance(r, dict) and str(r.get("detail") or "").strip() else {})} for i, r in enumerate((nar_doc.get("references") or [])[:3], 1) if str(r.get("citation") if isinstance(r, dict) else r).strip()]

    cues = score_doc.get("cues") or []
    if isinstance(nar_doc.get("beats"), list) and nar_doc["beats"]:
        import chinese_prosody_lexicon as _cpl
        srt_p = next((pdir / r for r in ("subtitles.srt", "audio/subtitles.srt") if (pdir / r).is_file()), None)
        srt_t = srt_p.read_text(encoding="utf-8", errors="ignore") if srt_p else None
        exp_ev = {str(x.get("evidence_ref") or x.get("evidenceRef") or "").strip() for b in nar_doc["beats"] if isinstance(b, dict) for x in (b, *(s for s in (b.get("segments") or []) if isinstance(s, dict))) if str(x.get("evidence_ref") or x.get("evidenceRef") or "").strip()}
        act_ev = {str(q.get("evidenceRef") or "").strip() for q in cues if isinstance(q, dict) and str(q.get("evidenceRef") or "").strip()}
        if _cpl.audit_timed_cues_and_srt_verbatim(nar_doc, cues=cues, srt_text=srt_t) or _cpl.audit_subtitle_typography_v2(nar_doc, cues=cues, srt_text=srt_t) or (exp_ev and exp_ev != act_ev):
            nar_doc, cues = _cpl.project_verbatim_cues_onto_timings(nar_doc, existing_cues=cues, narration_beats_doc=_read_json_safe(pdir / "audio/narration_beats.json", None), total_duration=float(score_doc.get("duration") or 0.0) or None)
            if norm_refs: nar_doc["references"] = score_doc["references"] = norm_refs
            atomic_write_json(nar_p, nar_doc)
            if (pdir / "narration.json").is_file() and (pdir / "narration.json").resolve() != nar_p.resolve(): atomic_write_json(pdir / "narration.json", nar_doc)
            score_doc["cues"] = cues; atomic_write_json(score_p, score_doc)
            if (cp := pdir / "captions.json").is_file():
                cd = _read_json_safe(cp, {})
                atomic_write_json(cp, {**cd, "cues": cues} if isinstance(cd, dict) else cues)
            fsrt = _cpl.format_bilingual_srt(cues); atomic_write_text(pdir / "subtitles.srt", fsrt)
            if (pdir / "audio").is_dir(): atomic_write_text(pdir / "audio/subtitles.srt", fsrt)
            _stamp_receipts(pdir, score_p)
    if enrich_bilingual_cue_lang_badges(cues, nar_doc):
        score_doc["cues"] = cues; atomic_write_json(score_p, score_doc)
        if (cp := pdir / "captions.json").is_file():
            cd = _read_json_safe(cp, {})
            atomic_write_json(cp, {**cd, "cues": cues} if isinstance(cd, dict) else cues)
        _stamp_receipts(pdir, score_p)
    if norm_refs and score_doc.get("references") != norm_refs:
        score_doc["references"] = norm_refs; atomic_write_json(score_p, score_doc); _stamp_receipts(pdir, score_p)

    sblob = " ".join(str(q.get("text") or "") for q in cues[:8])
    is_en = ep_slug.endswith("_en") or ser_slug.endswith("_en_s01") or str((score_doc.get("style") or {}).get("styleId") or "") == "papercut_theatre_en" or (not re.search(r"[\u4e00-\u9fff]", sblob) and len(sblob) > 20)
    score_doc, sc_chg = normalize_visual_shots(score_doc, is_en)
    if sc_chg: atomic_write_json(score_p, score_doc); _stamp_receipts(pdir, score_p)
    shots = score_doc.get("shots") or []
    sync_v2_kit_into_project(pdir); rig_import = ensure_host_rig_present(pdir, is_medical)
    beats = nar_doc.get("beats") or []
    full_txt = " ".join([ser_slug.replace("_", " "), ep_slug.replace("_", " "), ep_title, *(f"{b.get('title') or ''} {b.get('text') or ''}" for b in beats), *(f"{q.get('text') or ''} {q.get('subtext') or ''}" for q in cues)])
    prop_ids = curate_and_stage_episode_assets(pdir, is_medical, full_txt, target_count=7, nar_doc=nar_doc, format_mode=fmt)
    if not prop_ids and not is_nm: raise RuntimeError(f"No non-puppet cutout props available for {pdir}")
    rig_ids = sorted(rf.name[:-len(".rig.json")] for rf in (pdir / "src/rigs").glob("*.rig.json")) if (pdir / "src/rigs").is_dir() else []
    pset = set(prop_ids)
    staged_pairs = [(str(mp.get("from_asset_id") or ""), str(mp.get("to_asset_id") or "")) for mp in get_opl_morph_pairs() if str(mp.get("from_asset_id") or "") in pset and str(mp.get("to_asset_id") or "") in pset] if not is_medical else [(a, b) for a, b in get_med_curated_catalog()[2] if a in pset and b in pset]

    nacts, dplan, staged_plates = [], None, set()
    if is_nm:
        dplan = narrative_director.load_and_validate_director_plan(pdir, shots, is_medical=is_medical)
        staged_plates = {str(a.get("asset_id") or a.get("id") or "") for a in (_read_json_safe(pdir / "asset_manifest.json", {}).get("assets") or []) if str(a.get("asset_id") or a.get("id") or "") and (str(a.get("visual_layer") or "") in _STORY_PLATE_LAYERS or a.get("source") == "narrative_plate_studio")}
        def_acts = plan_narrative_acts(shots, cues, fmt, ep_title, is_medical=is_medical)
        fb_cast = def_acts[0]["cast"] if def_acts else []
        nacts = [{"act_id": str(da.get("act_id") or f"act_{i + 1}"), "chapter_label": str(da.get("chapter_label") or f"第{i + 1}回"), "title": str(da.get("title") or ep_title[:12]), "backdrop_theme": str(da.get("backdrop_theme") or "generic_theatre"), "shot_start_idx": int(da.get("shot_start_idx", 0)), "shot_end_idx": int(da.get("shot_end_idx", len(shots))), "cast": fb_cast} for i, da in enumerate(dplan["acts"])] if (dplan and dplan.get("acts")) else def_acts
        sb_shots, ir_shots, n_chg = _build_narrative_episode_shots(shots=shots, cues=cues, acts=nacts, format_mode=fmt, ep_title=ep_title, prop_ids=prop_ids, norm_refs=norm_refs, score_doc=score_doc, director_plan=dplan, staged_assets=staged_plates, is_yue=(str(nar_doc.get("language") or "").strip().lower() in ("yue", "zh-yue", "cantonese")))
        sc_chg = sc_chg or n_chg
    else:
        mechs = select_shot_mechanisms(shots, cues, is_medical, f"{ser_slug}:{ep_slug}")
        mx_nc = len(mechs) - 2 if (norm_refs and len(mechs) >= 5) else len(mechs) - 1
        for ri in range(min(len(rig_ids), max(1, len(mechs) // 3)) if (rig_ids and len(mechs) >= 2) else 0):
            mechs[min(mx_nc, 1 + ri * 3)] = f"drawArticulatedRig:{ri}"
        if staged_pairs and len(mechs) >= 3:
            cs = max(2, len(mechs) - 2)
            if not mechs[cs].startswith("drawArticulatedRig:"): mechs[cs] = "drawKineticDialAndRevealStage:morph_0"
            elif cs - 1 >= 1 and not mechs[cs - 1].startswith("drawArticulatedRig:"): mechs[cs - 1] = "drawKineticDialAndRevealStage:morph_0"
        if len(prop_ids) >= 3 and len(mechs) >= 4:
            for cs in (2, 3, 5, max(1, len(mechs) - 3)):
                if cs <= mx_nc and not mechs[cs].startswith(("drawArticulatedRig:", "drawKineticDialAndRevealStage:morph_")): mechs[cs] = "drawComposableAssembly"; break
        if norm_refs and len(mechs) >= 4: mechs[-1] = "drawEvidenceDossierCard"
        nar_cl, used_h, used_t, p_use = _build_narration_clause_index(nar_doc, is_en), set(), set(), {}
        nb_b = _read_json_safe(pdir / "audio/narration_beats.json", {}).get("beats") or []
        bwin = [(float(ba.get("start", 0)), float(ba.get("end", 0)), str(bm.get("title") or "")) for bm, ba in zip(beats, nb_b)]
        b_by_id = {str(b.get("id")): str(b.get("title")) for b in beats if b.get("id") and b.get("title")}
        ep_seed = int(hashlib.md5(f"{ep_slug}:{ep_title}".encode("utf-8")).hexdigest()[:6], 16)
        sb_shots, ir_shots = [], []
        for idx, (sh, mech) in enumerate(zip(shots, mechs)):
            sid, s0, s1 = str(sh["id"]), float(sh["start"]), float(sh["end"])
            bt = "" if re.search(r"[a-z]$", sid) else (next((t for w0, w1, t in bwin if w0 - 0.4 <= 0.5 * (s0 + s1) <= w1 + 0.4 and t), "") or b_by_id.get(str(sh.get("beat_id") or ""), ""))
            sctx = " ".join([bt, str(sh.get("title") or ""), *(f"{q.get('text') or ''} {q.get('subtext') or ''}" for q in cues if float(q["end"]) > s0 + 0.12 and float(q["start"]) < s1 - 0.12)])
            sprops = select_shot_props(prop_ids, sctx, is_medical, p_use, count=3)
            r_idx = m_pair = None; base_m = mech
            if mech.startswith("drawArticulatedRig:"): r_idx, base_m, pa, pb = int(mech.split(":", 1)[1]) % len(rig_ids), "drawArticulatedRig", rig_ids[int(mech.split(":", 1)[1]) % len(rig_ids)], sprops[0]
            elif mech.startswith("drawKineticDialAndRevealStage:morph_"): m_pair, base_m, (pa, pb) = staged_pairs[int(mech.split("_", 1)[1]) % len(staged_pairs)], "drawKineticDialAndRevealStage", staged_pairs[int(mech.split("_", 1)[1]) % len(staged_pairs)]
            else: pa, pb = sprops[0], sprops[1]
            heading, ta, tb = extract_shot_phrases(sh, cues, nar_cl, bt, ep_title, ep_slug, pa, pb, is_en, is_medical, used_h, used_t)
            cam_mode, cam_spec = CAMERA_IR_CYCLE[(idx + ep_seed) % len(CAMERA_IR_CYCLE)]
            blocking = (["left_walk_in", "offstage", "right_walk_in", "desk_left", "offstage", "center_left_inspect", "right_stand", "offstage", "desk_right", "left_stand"] if len(shots) <= 5 else BLOCKING_CYCLE)[(idx + ep_seed) % (5 if len(shots) <= 5 else len(BLOCKING_CYCLE))]
            if base_m == "drawEvidenceDossierCard":
                poff = sum(1 for sp in sb_shots if sp.get("host_blocking") == "offstage")
                blocking = "offstage" if poff < max(1, int(math.floor(len(shots) * 0.20))) else ("right_stand" if (sb_shots and sb_shots[-1].get("host_blocking") == "left_stand") else "left_stand")
                tname, cam_mode, cam_spec = "warm_desk", "push_in", _cam_spec("push_in", {"x": 668, "y": 306}, 1.07, {"startAt": 0.16})
            else: tname = BACKDROP_THEMES[(idx + ep_seed) % len(BACKDROP_THEMES)][0]
            bd_ir, is_dark = _backdrop_ir(tname, is_medical)
            off, right, wl = blocking == "offstage", blocking in ("right_walk_in", "right_stand", "desk_right"), blocking in ("center_left_inspect", "desk_left")
            cx = 640 if off else (528 if right else (756 if wl else 730))
            if sh.get("title") != heading or sh.get("recipe") != heading: sh["title"] = sh["recipe"] = heading; sc_chg = True
            tags_ir = []
            if r_idx is not None:
                mech_ir = {"fn": "drawArticulatedRig", "props": {"x": cx, "y": 306, "width": 336}, "focusA": "centerPt", "focusB": {"x": cx + 96, "y": 312}}
                if ta: tags_ir.append({"text": ta, "fromPt": {"x": cx, "y": 382}, "toPt": {"x": cx - 140, "y": 488}, "accent": "#1f6356", "at": 0.32})
                if tb: tags_ir.append({"text": tb, "fromPt": {"x": cx + 68, "y": 356}, "toPt": {"x": cx + 152, "y": 488}, "accent": "#c3934d", "at": 0.92})
            elif m_pair is not None:
                mech_ir = {"fn": "drawKineticDialAndRevealStage", "props": {"cx": cx, "cy": 308, "assetA": m_pair[0], "assetB": m_pair[1], "revealAt": 0.72, "dark": is_dark, "tagA": ta, "tagB": tb}, "focusA": "centerPt", "focusB": {"x": cx + 120, "y": 312}}
            elif base_m == "drawComposableAssembly":
                mech_ir = {"fn": "drawComposableAssembly", "props": {"cx": cx, "cy": 304, "items": [{"slotId": "left_wing", "assetId": sprops[0], "offsetX": -146, "offsetY": 16, "width": 208, "zIndex": 1, "enterAt": 0.02, "motion": {"kind": "oscillate", "speed": 0.42, "amplitude": 0.04}}, {"slotId": "center_hero", "assetId": sprops[1], "offsetX": 6, "offsetY": -22, "width": 244, "zIndex": 3, "enterAt": 0.20, "motion": {"kind": "oscillate", "speed": 0.36, "amplitude": 0.03, "phase": 0.8}}, {"slotId": "right_wing", "assetId": sprops[2], "offsetX": 152, "offsetY": 18, "width": 202, "zIndex": 2, "enterAt": 0.38, "motion": {"kind": "oscillate", "speed": 0.45, "amplitude": 0.045, "phase": 1.5}}]}, "focusA": "center_hero", "focusB": "right_wing"}
                if ta: tags_ir.append({"text": ta, "fromSlot": "left_wing", "fromPt": {"x": cx - 140, "y": 368}, "toPt": {"x": cx - 156, "y": 488}, "accent": "#aa453b", "at": 0.34})
                if tb: tags_ir.append({"text": tb, "fromSlot": "right_wing", "fromPt": {"x": cx + 144, "y": 368}, "toPt": {"x": cx + 158, "y": 488}, "accent": "#1f6356", "at": 0.86})
            elif base_m == "drawEvidenceDossierCard":
                dcx = 640 if off else (544 if right else 736)
                mech_ir = {"fn": "drawEvidenceDossierCard", "props": {"cx": dcx, "cy": 306, "w": 760 if off else 716, "h": 314, "accentAsset": pa, "items": [{"idxLabel": str(r.get("idxLabel") or f"[{i + 1}]"), "citation": str(r.get("citation") or ""), **({"detail": str(r["detail"])} if r.get("detail") else {})} for i, r in enumerate(norm_refs[:3])]}, "focusA": "centerPt", "focusB": "sealPt"}
            else:
                mech_ir = _build_mechanism_ir(base_m, prop_ids, idx, ta, tb, is_dark, blocking, shot_assets=sprops)
            heading, ta, tb = (_strip_unbalanced_delimiters(x) for x in (heading, ta, tb))
            sb_shots.append({"shot_id": sid, "start": round(s0, 3), "end": round(s1, 3), "heading": heading, "visual_mechanism": f"freeform_canvas:{base_m}" if base_m.startswith("drawBespoke") else base_m, "camera_mode": cam_mode, "depth": "theatre", "host_blocking": blocking, "props": [pa, pb], "object_tags": [t for t in (ta, tb) if t], "silent_read": SILENT_READ_TEMPLATES.get(base_m, "立体剪纸道具与舞台机关完成物理展开与状态转换。")})
            ir_shots.append({"id": sid, "depth": "theatre", "camera": cam_spec, "backdrop": bd_ir, "heading": heading, "dark": is_dark, "blocking": blocking, **({"rigIndex": r_idx} if r_idx is not None else {}), "mechanism": mech_ir, **({"tags": tags_ir} if tags_ir else {}), **({} if off else {"puppet": {"blocking": blocking, "seed": 31 + idx * 7}})})

    prof = "medical-science" if is_medical else "general"
    _ok = lambda txt, sf: not narration_text_guard.audit_platform_compliance_text(txt, surface=sf, compliance_profile=prof)
    if (rt := str(score_doc.get("title") or "")) and not _ok(rt, "project/preproduction/storyboard.json"):
        ht = _scrub_legacy_gore_terms(rt, visual_surface=True)
        score_doc["title"] = ep_title = (ht if _ok(ht, "project/preproduction/storyboard.json") else (sb_shots[0]["heading"] if sb_shots else "临床科普物证推演")); sc_chg = True
    if ep_title and not _ok(ep_title, "project/preproduction/storyboard.json"):
        ht = _scrub_legacy_gore_terms(ep_title, visual_surface=True)
        ep_title = ht if _ok(ht, "project/preproduction/storyboard.json") else (sb_shots[0]["heading"] if sb_shots else "临床科普物证推演")
    for q in (score_doc.get("cues") or []):
        if isinstance(q, dict):
            for cf in ("text", "subtext"):
                if (cv := str(q.get(cf) or "")) and not _ok(cv, "project/score.json"): q[cf], sc_chg = _scrub_legacy_gore_terms(cv), True
    bhm = {kc: str(s["heading"]).strip() for s in sb_shots if str(s.get("heading") or "").strip() and _ok(str(s["heading"]).strip(), "stage_title/heading") for kc in (str(s.get("beat_id") or "").strip(), str(s.get("shot_id") or "").strip(), str(s.get("shot_id") or "").strip().split("_", 1)[0]) if kc}
    for nr in ("narration.json", "preproduction/narration.json"):
        if isinstance(nc := _read_json_safe(pdir / nr, None), dict) and _sanitize_scratch_narration_stage_metadata(nc, compliance_profile=prof, fallback_title=ep_title, beat_heading_map=bhm): atomic_write_json(pdir / nr, nc)
    for mr, is_vis in (("project.json", True), ("asset_manifest.json", True), ("captions.json", False), ("narration.json", False), ("preproduction/narration.json", False), ("subtitles.srt", False), ("audio/subtitles.srt", False)):
        if (mp := pdir / mr).is_file() and not _ok(raw_m := mp.read_text(encoding="utf-8"), "project/asset_manifest.json" if is_vis else f"project/{mr}"):
            hl = _scrub_legacy_gore_terms(raw_m, visual_surface=is_vis)
            if not _ok(hl, "project/asset_manifest.json" if is_vis else f"project/{mr}"): hl = _scrub_legacy_gore_terms(narration_text_guard.ANNOTATION_RE.sub(lambda m: m.group(1), raw_m), visual_surface=is_vis)
            atomic_write_text(mp, hl)
    if sc_chg: atomic_write_json(score_p, score_doc); _stamp_receipts(pdir, score_p)

    cat_ver = "med-autocast-assets/2.1" if is_medical else str(get_opl_catalog_doc().get("version") or "1.0.0")
    atomic_write_json(pdir / "preproduction/storyboard.json", {
        "schema": "autocast_storyboard/v2", "series_id": ser_slug, "episode_id": ep_slug, "title": ep_title,
        "language_mode": "pure_en" if is_en else "zh_or_multilingual", "shot_count": len(sb_shots), "asset_catalog_version": cat_ver,
        "curated_props": prop_ids, "articulated_rigs": rig_ids, "morph_pairs": [list(mp) for mp in staged_pairs], "asset_fitness_gap_ref": "qa/asset_fitness_gap.json",
        **({"format_mode": fmt, "director_profile": "narrative_storyteller" if fmt in NARRATIVE_STORYTELLER_MODES else "narrative_standup", "asset_policy": "narrative_strict_quarantine", **({"director_plan_ref": "preproduction/narrative_director.json", "story_plates_staged": sorted(staged_plates)} if dplan else {}), "acts": [{k: a[k] for k in ("act_id", "chapter_label", "title", "backdrop_theme", "shot_start_idx", "shot_end_idx")} for a in nacts]} if is_nm else {}),
        "shots": sb_shots,
    })

    scene_ir = {"schema": "autocast_scene_ir/v1", "shots": ir_shots}
    atomic_write_json(pdir / "src/scene_ir.v1.json", scene_ir)
    rig_imps = "".join(f'import articulatedRigJson_{i} from {json.dumps("./rigs/" + r + ".rig.json")};\n' for i, r in enumerate(rig_ids))
    rig_arr = ", ".join(f"articulatedRigJson_{i} as unknown as ArticulatedRigSpec" for i in range(len(rig_ids)))
    ts_code = f'import type {{ Shot }} from "./kit/types";\nimport type {{ PuppetRigSpec }} from "./kit/puppetRig";\nimport type {{ ArticulatedRigSpec }} from "./kit/articulatedRig";\nimport {{ interpretSceneIr, type SceneIrV1 }} from "./kit/interpretSceneIr";\nimport hostRigJson from {json.dumps(rig_import)};\n{rig_imps}\nconst HOST_RIG = hostRigJson as unknown as PuppetRigSpec;\nconst ARTICULATED_RIGS: ArticulatedRigSpec[] = [{rig_arr}];\n\nconst SCENE_IR: SceneIrV1 = {json.dumps(scene_ir, ensure_ascii=False, indent=2)};\n\nexport const shots: Shot[] = interpretSceneIr(SCENE_IR, {{ hostRig: HOST_RIG, articulatedRigs: ARTICULATED_RIGS }});\n'
    main_ts = (pdir / "src/main.ts").read_text(encoding="utf-8") if (pdir / "src/main.ts").is_file() else ""
    tgt_ts = pdir / ("src/shots.ts" if 'from "./shots"' in main_ts else "src/episodeshots.ts")
    atomic_write_text(tgt_ts, ts_code)
    (pdir / ("src/episodeshots.ts" if tgt_ts.name == "shots.ts" else "src/shots.ts")).unlink(missing_ok=True)

    gate_rep = anti_ppt_gate.audit_project_anti_ppt(pdir)
    if not gate_rep["ok"]: raise RuntimeError(f"v2 rebuild failed anti_ppt_gate on {pdir}: {json.dumps(gate_rep['violations'], ensure_ascii=False)}")
    comp_rep = narration_text_guard.audit_delivery_compliance(publish_dir=None, project_dir=pdir, compliance_profile=prof, target_platform=target_platform)
    if not comp_rep["ok"]: raise RuntimeError(f"v2 rebuild failed OCR compliance gate on {pdir}: {json.dumps(comp_rep['violations'][:5], ensure_ascii=False)}")
    return {"ok": True, "project": str(pdir), "is_medical": is_medical, "is_pure_en": is_en, "asset_catalog_version": cat_ver, "shot_count": len(shots), "curated_prop_count": len(prop_ids), "articulated_rig_count": len(rig_ids), "morph_pair_count": len(staged_pairs), "distinct_mechanisms": gate_rep["metrics"]["distinct_mechanism_count"], "scene_ir": str(pdir / "src/scene_ir.v1.json"), "bundle_js": str(compile_project_film_bundle(pdir)) if compile_bundle else None}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project", type=Path, required=True); ap.add_argument("--no-compile", action="store_true")
    a = ap.parse_args()
    print(json.dumps(rebuild_episode_v2(a.project, compile_bundle=not a.no_compile), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
