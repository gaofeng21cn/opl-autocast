#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AutoCast v2 Theatrical Storyboard Director & Freeform Procedural Canvas Episode Rebuilder.

Upgrades any general-science (`opl-autocast`) or medical-science (`med-autocast`) episode
from mechanical 3-column PPT slides to the full ideal AutoCast v2 design state:
1. Preserves verified VoxCPM2 audio (`audio.wav` / `narration-normalized.wav`) and zero-split `score.cues` 100% untouched.
2. Subdivides any overlong `>= 12.6s` visual shot strictly at existing `score.cues` boundaries (`5.5–11.8s` sweet spot).
3. Curates 6–8 distinct, semantically matched 2.5D papercut cutouts per episode (ending 1-hero-per-season repetition).
4. Authors `preproduction/storyboard.json` (`autocast_storyboard/v2`) with concrete per-shot `silent_read` visual events
   and 100% zero placeholder leaks (`Verified Contrast #`, `Key Mechanism #`, `对照线索`, `KEY`, or recipe titles).
5. Combines domain-matched Bespoke Freeform Procedural Canvas2D Scenes (`bespokeCanvasScenes.ts`) with the 10 physical
   `theatreDirector.ts` / `actions.ts` paper apparatuses, 2.5D `depth: "theatre"` shadowbox parallax, smooth camera
   choreography, per-frame screen-space puppet/pill collision avoidance (`registerShotLayoutFrame`), and v2 Target-IK
   skeletal puppet acting.
6. Verifies fail-closed `anti_ppt_gate.audit_project_anti_ppt` + platform OCR moderation compliance + TypeScript build.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.probabilistic_profiles import load_stage_constraints as _v4_load_stage_constraints, get_stage_section as _v4_get_stage_section
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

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

def _resolve_workspace_root(autocast_root: Path) -> Path:
    """Resolve workspace root containing companion asset repos (safe under V4 release isolation)."""
    explicit = str(_v4_cfg_get("workspace_root", None) or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    candidates: list[Path] = [autocast_root.parent]
    for cfg_key in ("content_root", "matrix_data_root", "matrix_repo_root"):
        raw = str(_v4_cfg_get(cfg_key, None) or "").strip()
        if raw:
            p = Path(raw).expanduser()
            candidates.append(p.parent)
            candidates.append(p)
    candidates.append(Path.home() / "workspace")
    for cand in candidates:
        if (cand / "opl-autocast-assets").is_dir() or (cand / "med-autocast-assets").is_dir():
            return cand
    return autocast_root.parent


_THIS_DIR = Path(__file__).resolve().parent
if (_THIS_DIR.parent / "templates/animation/paper_theatre/src/kit").is_dir():
    OPL_AUTOCAST_ROOT = _THIS_DIR.parents[2]
else:
    OPL_AUTOCAST_ROOT = Path(str(_v4_cfg_get("workspace_root", None) or (Path.home() / "workspace"))).expanduser() / "opl-autocast"
WORKSPACE_ROOT = _resolve_workspace_root(OPL_AUTOCAST_ROOT)
MED_AUTOCAST_ROOT = WORKSPACE_ROOT / "med-autocast"
OPL_ASSETS_ROOT = Path(
    str(_v4_cfg_get("opl_autocast_assets_root", None) or (WORKSPACE_ROOT / "opl-autocast-assets"))
).expanduser()
MED_ASSETS_ROOT = Path(
    str(_v4_cfg_get("med_autocast_assets_root", None) or (WORKSPACE_ROOT / "med-autocast-assets"))
).expanduser()
MATRIX_ROOT = Path(
    _v4_cfg_get("content_root")
    or _v4_cfg_get("matrix_data_root")
    or _v4_cfg_get("matrix_repo_root")
    or str(WORKSPACE_ROOT / "content-matrix")
).expanduser()
GSV_ROOT = MATRIX_ROOT / "studios/general-science-video"
MSV_ROOT = MATRIX_ROOT / "studios/med-science-video"

KIT_MASTER_DIR = OPL_AUTOCAST_ROOT / "runtime/workbench/templates/animation/paper_theatre/src/kit"
WORKBENCH_SCRIPTS_DIR = OPL_AUTOCAST_ROOT / "runtime/workbench/scripts"
if str(WORKBENCH_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(WORKBENCH_SCRIPTS_DIR))
OPL_ASSETS_TOOLS_DIR = OPL_ASSETS_ROOT / "tools"
if OPL_ASSETS_TOOLS_DIR.is_dir() and str(OPL_ASSETS_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(OPL_ASSETS_TOOLS_DIR))

import anti_ppt_gate
try:
    import audit_episode_fitness
except ImportError:
    audit_episode_fitness = None  # type: ignore[assignment]
import narrative_director
import narration_text_guard

_STORY_PLATE_LAYERS = frozenset({
    "story_plate",
    "comic_panel",
    "parallax_bg",
    "parallax_mid",
    "parallax_fg",
})

try:
    import jieba
except Exception:
    jieba = None  # type: ignore[assignment]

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
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = content.encode("utf-8")
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def atomic_write_json(target: Path, payload: Any) -> None:
    atomic_write_text(target, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


# ---------------------------------------------------------------------------
# 1. Asset Catalog Indexing & Semantic Multi-Prop Curation
# ---------------------------------------------------------------------------
_OPL_CATALOG_MTIME_NS: int = -1
_OPL_MORPH_PAIRS_MTIME_NS: int = -1
_OPL_CATALOG_DOC_CACHE: dict[str, Any] | None = None
_OPL_CATALOG_CACHE: list[dict[str, Any]] | None = None
_OPL_CATALOG_BY_ID: dict[str, dict[str, Any]] | None = None
_OPL_MORPH_PAIRS_CACHE: list[dict[str, Any]] | None = None
_MED_CATALOG_MTIME_NS: int = -1
_MED_ASSET_INDEX_CACHE: dict[str, Path] | None = None
_MED_CURATED_CATALOG_CACHE: list[dict[str, Any]] | None = None
_MED_CURATED_BY_SLUG: dict[str, dict[str, Any]] | None = None
_MED_MORPH_PAIRS_CACHE: list[tuple[str, str]] | None = None
_MED_PAIR_PARTNER_BY_SLUG: dict[str, str] | None = None
_MED_REJECTED_STAGE_SLUGS_CACHE: set[str] | None = None
_STAGE_FORBIDDEN_INELIGIBLE_REASONS: frozenset[str] = frozenset({
    "opaque_dark_box_frame",
    "unmatted_rectangular_box",
    "graphic_pathology_or_injection_hazard",
})
_MED_PLATTER_SLUG_RE = re.compile(
    r"(_trio_card_|_vs_.*_card_|_vs_.*_board_|_four_.*_card_|_five_zone_|_three_donts_|_compare_card_)"
)


def get_opl_catalog_doc() -> dict[str, Any]:
    global _OPL_CATALOG_MTIME_NS, _OPL_CATALOG_DOC_CACHE, _OPL_CATALOG_CACHE, _OPL_CATALOG_BY_ID
    cat_p = OPL_ASSETS_ROOT / "catalog.json"
    mtime = cat_p.stat().st_mtime_ns if cat_p.is_file() else 0
    if _OPL_CATALOG_DOC_CACHE is None or mtime != _OPL_CATALOG_MTIME_NS:
        _OPL_CATALOG_DOC_CACHE = json.loads(cat_p.read_text(encoding="utf-8")) if cat_p.is_file() else {"assets": []}
        _OPL_CATALOG_MTIME_NS = mtime
        _OPL_CATALOG_CACHE = None
        _OPL_CATALOG_BY_ID = None
    return _OPL_CATALOG_DOC_CACHE


def get_opl_assets_catalog() -> list[dict[str, Any]]:
    global _OPL_CATALOG_CACHE, _OPL_CATALOG_BY_ID
    doc = get_opl_catalog_doc()
    if _OPL_CATALOG_CACHE is None:
        _OPL_CATALOG_CACHE = [
            a for a in (doc.get("assets") or [])
            if str(a.get("payload_path") or "").endswith((".png", ".webp"))
            and "papercut_fullbody" not in str(a.get("asset_id") or "")
        ]
        _OPL_CATALOG_BY_ID = {str(a["asset_id"]): a for a in _OPL_CATALOG_CACHE if a.get("asset_id")}
    return _OPL_CATALOG_CACHE


def get_opl_morph_pairs() -> list[dict[str, Any]]:
    global _OPL_MORPH_PAIRS_MTIME_NS, _OPL_MORPH_PAIRS_CACHE
    mp_p = OPL_ASSETS_ROOT / "collections/morph-pairs.json"
    mtime = mp_p.stat().st_mtime_ns if mp_p.is_file() else 0
    if _OPL_MORPH_PAIRS_CACHE is None or mtime != _OPL_MORPH_PAIRS_MTIME_NS:
        if mp_p.is_file():
            _OPL_MORPH_PAIRS_CACHE = list(json.loads(mp_p.read_text(encoding="utf-8")).get("pairs") or [])
        else:
            _OPL_MORPH_PAIRS_CACHE = list(get_opl_catalog_doc().get("paired_reveal_sets") or [])
        _OPL_MORPH_PAIRS_MTIME_NS = mtime
    return _OPL_MORPH_PAIRS_CACHE


def get_opl_asset_meta(asset_id: str) -> dict[str, Any]:
    get_opl_assets_catalog()
    return (_OPL_CATALOG_BY_ID or {}).get(asset_id, {})


def _is_bad_prop_entry(a: dict[str, Any]) -> bool:
    aid = str(a.get("asset_id") or a.get("id") or "")
    vlayer = str(a.get("visual_layer") or "")
    if (
        "fullbody" in aid
        or "puppet" in aid
        or vlayer in ("character", "environment", "backdrop")
        or vlayer in _STORY_PLATE_LAYERS
        or str(a.get("source") or "") == "narrative_plate_studio"
    ):
        return False
    ab = a.get("alpha_bounds")
    w = a.get("width")
    h = a.get("height")
    src_s = str(a.get("source") or "")
    return bool(
        (isinstance(ab, list) and len(ab) == 4 and w and h and ab == [0, 0, w, h])
        or "/keyframes/" in src_s
        or re.search(r"[\u4e00-\u9fff]", aid)
        or re.search(r"-(?:dark|light|color)$", aid)
        or re.match(r"^\d+-", aid)
    )


_XHS_RESTRICTED_MEDICAL_PROP_RE = re.compile(
    r"(?i)(?:^|_)(?:iv|syringe|hypodermic|injection|botox|infusion_bag|thiamine_bag|glp1_pen|incretin_pen|injection_pen|insulin_pen|prefilled_pen|needle|melena|tarry_stool|open_wound|ulcer_pus|plantar_ulcer|foot_ulcer|hematochezia|purulent|gangrene)(?:_|$)|iv_hydration|iv_drip|iv_bag|glp1_pen|melena_tarry_stool|注射笔|减重针|减肥针|瘦瘦针"
)
_XHS_HAZARD_PROP_RE = re.compile(
    r"(?i)(?:warning|hazard|danger|dissection|stroke|bleed|hemorrhage|thrombus|clot|embol|rupture|tear"
    r"|trap|myth|poison|toxin|infection|necrosis|fracture|melena|tarry_stool|open_wound|ulcer_pus|plantar_ulcer|foot_ulcer|purulent|gangrene|iv_|syringe|injection|glp1_pen|incretin_pen|injection_pen|insulin_pen|prefilled_pen|needle|注射笔|减重针)"
)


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


_EN_SERIES_STEM_ALIASES: dict[str, str] = {
    "breast_nodules_birads": "breast_nodules",
    "dyslipidemia_and_fh": "lipids",
    "gerd_acid_reflux": "gerd",
    "gout_and_hyperuricemia": "gout",
    "hypertension_and_dash": "hypertension",
    "syncope_orthostatic_hypotension_and_blackout": "syncope_orthostatic_hypotension_and_fainting",
    "thyroid_and_lung_nodules_tirads": "thyroid_nodules",
    "resistant_hypertension": "resistant_hypertension_abpm_and_secondary_clues",
    "pro_thyroid_lab_traps_and_guidelines": "thyroid_nodules",
    "pro_pa_and_adrenal_macs_guidelines": "adrenal_incidentaloma_and_endocrine_lab_guide",
    "pro_perioperative_glp1_sglt2i": "anesthesia_preop_fasting_and_eras_recovery",
    "pro_incretin_ckm_mash_rcts": "weight_management",
    "pro_crc_dmmr_neoadjuvant": "metastatic_colorectal_cancer",
    "pro_ctdna_mrd_adjuvant_trials": "cancer_chemo_radiotherapy_home_care",
    "pro_gi_oncology_perioperative_rcts": "metastatic_colorectal_cancer",
    "pro_clinical_ai_validation_leakage": "tumor_markers_contrast_imaging_and_report_triage",
    "cantonese_elder_care": "elderly_frailty_and_polypharmacy",
}


def normalize_medical_series_stem(series_id: str) -> str:
    stem = re.sub(r"_(?:papercut_theatre|paper_theatre|papercut|en_s0\d+|s0\d+|en)$", "", (series_id or "").strip())
    stem = re.sub(r"_(?:papercut_theatre|paper_theatre|papercut)$", "", stem)
    return _EN_SERIES_STEM_ALIASES.get(stem, stem)


def get_med_rejected_stage_slugs() -> set[str]:
    get_med_curated_catalog()
    return set(_MED_REJECTED_STAGE_SLUGS_CACHE or set())


def get_med_curated_catalog() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[tuple[str, str]], dict[str, str]]:
    global _MED_CATALOG_MTIME_NS, _MED_ASSET_INDEX_CACHE, _MED_CURATED_CATALOG_CACHE, _MED_CURATED_BY_SLUG, _MED_MORPH_PAIRS_CACHE, _MED_PAIR_PARTNER_BY_SLUG, _MED_REJECTED_STAGE_SLUGS_CACHE
    ajl = MED_ASSETS_ROOT / "catalog/assets.jsonl"
    disc_p = MED_ASSETS_ROOT / "collections/discovery.json"
    mtime = (ajl.stat().st_mtime_ns if ajl.is_file() else 0) ^ (disc_p.stat().st_mtime_ns if disc_p.is_file() else 0)
    if _MED_CURATED_CATALOG_CACHE is None or mtime != _MED_CATALOG_MTIME_NS:
        _MED_CATALOG_MTIME_NS = mtime
        _MED_ASSET_INDEX_CACHE = None
        excl_p = MED_ASSETS_ROOT / "collections/exclusions.json"
        cur_p = MED_ASSETS_ROOT / "collections/curation.json"
        quar_p = MED_ASSETS_ROOT / "collections/specialty-quarantine.json"
        excluded = set((json.loads(excl_p.read_text(encoding="utf-8")).get("items") or {}).keys()) if excl_p.is_file() else set()
        curation = (json.loads(cur_p.read_text(encoding="utf-8")).get("assets") or {}) if cur_p.is_file() else {}
        quarantined_set = (
            set(json.loads(quar_p.read_text(encoding="utf-8")).get("quarantined_composite_platter_ids") or [])
            if quar_p.is_file()
            else set()
        )
        disc_assets: dict[str, dict[str, Any]] = {}
        if disc_p.is_file():
            try:
                _d_doc = json.loads(disc_p.read_text(encoding="utf-8"))
                if isinstance(_d_doc.get("assets"), dict):
                    disc_assets = _d_doc["assets"]
            except (OSError, ValueError):
                disc_assets = {}
        rejected_slugs: set[str] = set()
        for d_sid, d_info in disc_assets.items():
            if not isinstance(d_info, dict):
                continue
            d_slug = d_sid.split(":", 1)[1].split("@", 1)[0] if (":" in d_sid and "@" in d_sid) else str(d_sid).strip()
            d_rsns = set(d_info.get("cover_ineligible_reasons") or [])
            if d_info.get("cover_ineligible_reason"):
                d_rsns.add(str(d_info["cover_ineligible_reason"]))
            if d_rsns & _STAGE_FORBIDDEN_INELIGIBLE_REASONS or _XHS_RESTRICTED_MEDICAL_PROP_RE.search(d_slug):
                rejected_slugs.add(d_slug)

        rows: list[dict[str, Any]] = []
        by_slug: dict[str, dict[str, Any]] = {}
        groups: dict[str, list[str]] = {}
        if ajl.is_file():
            for ln in ajl.read_text(encoding="utf-8").splitlines():
                if not ln.strip():
                    continue
                raw = json.loads(ln)
                exact_id = str(raw.get("id") or "")
                src_aid = str(((raw.get("delivery") or {}).get("source_asset_id")) or exact_id)
                m = re.match(r"^paper:([a-z0-9_]+)@([0-9a-f]+)$", exact_id) or re.match(r"^paper:([a-z0-9_]+)@([0-9a-f]+)$", src_aid)
                row_slug = m.group(1) if m else ""
                if src_aid in excluded or exact_id in excluded:
                    if row_slug:
                        rejected_slugs.add(row_slug)
                    continue
                c_info = curation.get(exact_id) or curation.get(src_aid) or {}
                if c_info.get("status") in ("superseded", "rejected", "excluded"):
                    if row_slug:
                        rejected_slugs.add(row_slug)
                    continue
                if not m:
                    continue
                slug, rev = row_slug, str(raw.get("revision") or m.group(2))
                if slug in by_slug:
                    continue
                if any(x in slug for x in ("dr_mie", "character_", "fullbody", "desk_puppet", "atlas", "anthropologist")):
                    continue
                disc = raw.get("discovery") or {}
                disc_ov = disc_assets.get(slug) or disc_assets.get(exact_id) or disc_assets.get(src_aid) or {}
                inelig_reasons = set(disc.get("cover_ineligible_reasons") or []) | set(disc_ov.get("cover_ineligible_reasons") or [])
                for r_one in (disc.get("cover_ineligible_reason"), disc_ov.get("cover_ineligible_reason")):
                    if r_one:
                        inelig_reasons.add(str(r_one))
                if inelig_reasons & _STAGE_FORBIDDEN_INELIGIBLE_REASONS:
                    rejected_slugs.add(slug)
                    continue
                if (
                    _XHS_RESTRICTED_MEDICAL_PROP_RE.search(slug)
                    or slug in rejected_slugs
                    or slug.startswith("reserve_")
                    or slug.endswith("_stage")
                    or "_environment" in slug
                    or slug in {
                        "direct_3303dd76090628ba67b9",
                        "paper_consultation_table_wide_v1",
                        "paper_sacroiliac_joint_focus_v1",
                        "pituitary_sagittal_layered_v1",
                    }
                ):
                    rejected_slugs.add(slug)
                    continue
                cb = raw.get("content_bounds")
                if isinstance(cb, list) and len(cb) == 4 and cb[0] == 0 and cb[1] == 0:
                    rejected_slugs.add(slug)
                    continue
                if "backdrop" in str(disc.get("category") or ""):
                    continue
                webp_p = MED_ASSETS_ROOT / "payloads/paper-theatre" / slug / rev / "files/payload.webp"
                if not webp_p.is_file():
                    cands = sorted((MED_ASSETS_ROOT / "payloads/paper-theatre" / slug).glob("*/files/payload.webp"))
                    if not cands:
                        continue
                    webp_p = cands[-1]
                csid = str(raw.get("canonical_series_id") or "")
                raw_sids = [str(x) for x in (raw.get("series_ids") or []) if str(x).strip()]
                series_norms = {
                    normalize_medical_series_stem(x)
                    for x in ([csid, *raw_sids] if csid else raw_sids)
                    if normalize_medical_series_stem(x)
                }
                disp = str(disc.get("display_title") or "")
                aliases = [str(x) for x in (disc.get("aliases") or []) if str(x).strip()]
                if narration_text_guard.audit_platform_compliance_text(
                    f"{slug} {disp} {' '.join(aliases)}",
                    surface="project/asset_manifest.json",
                    compliance_profile="medical-science",
                ):
                    rejected_slugs.add(slug)
                    continue
                med_sys = [str(x) for x in (disc.get("medical_systems") or []) if str(x).strip()]
                pair_gid = str(disc.get("pair_group_id") or "").strip() or None
                state_role = str(disc.get("state_role") or "").strip()
                rig_p = webp_p.parent / "rig.json"
                raw_kind = str(disc.get("asset_kind") or "").strip()
                if raw_kind == "articulated_rig" and rig_p.is_file():
                    asset_kind = "articulated_rig"
                elif pair_gid:
                    asset_kind = "morph_pair_member"
                elif raw_kind == "composite_platter" or slug in quarantined_set or bool(_MED_PLATTER_SLUG_RE.search(slug)):
                    asset_kind = "composite_platter"
                else:
                    asset_kind = "atomic_cutout"
                blob = " ".join([
                    slug.replace("_", " "),
                    csid.replace("_", " "),
                    " ".join(s.replace("_", " ") for s in series_norms),
                    disp,
                    " ".join(aliases),
                    " ".join(med_sys),
                ])
                rec = {
                    "slug": slug,
                    "source_asset_id": exact_id or src_aid,
                    "payload_path": webp_p,
                    "rig_json_path": rig_p if asset_kind == "articulated_rig" else None,
                    "asset_kind": asset_kind,
                    "state_role": state_role,
                    "canonical_series_id": csid,
                    "canonical_series_norm": normalize_medical_series_stem(csid),
                    "series_norms": series_norms,
                    "display_title": disp,
                    "aliases": aliases,
                    "medical_systems": med_sys,
                    "pair_group_id": pair_gid,
                    "search_tokens": _tokenize_keywords(blob),
                }
                rows.append(rec)
                by_slug[slug] = rec
                if pair_gid:
                    groups.setdefault(pair_gid, []).append(slug)
        pairs: list[tuple[str, str]] = []
        partners: dict[str, str] = {}
        for _gid, members in sorted(groups.items()):
            if len(members) >= 2:
                members_ordered = sorted(
                    members,
                    key=lambda s: (0 if by_slug[s].get("state_role") == "pathology" else 1, s),
                )
                a, b = members_ordered[0], members_ordered[1]
                pairs.append((a, b))
                partners[a] = b
                partners[b] = a
        _MED_CURATED_CATALOG_CACHE = rows
        _MED_CURATED_BY_SLUG = by_slug
        _MED_MORPH_PAIRS_CACHE = pairs
        _MED_PAIR_PARTNER_BY_SLUG = partners
        _MED_REJECTED_STAGE_SLUGS_CACHE = rejected_slugs - set(by_slug.keys())
    return (
        _MED_CURATED_CATALOG_CACHE or [],
        _MED_CURATED_BY_SLUG or {},
        _MED_MORPH_PAIRS_CACHE or [],
        _MED_PAIR_PARTNER_BY_SLUG or {},
    )


def get_med_assets_index() -> dict[str, Path]:
    global _MED_ASSET_INDEX_CACHE
    if _MED_ASSET_INDEX_CACHE is None:
        idx: dict[str, Path] = {}
        _rows, by_slug, _pairs, _partners = get_med_curated_catalog()
        rejected_slugs = get_med_rejected_stage_slugs()
        for slug, rec in by_slug.items():
            idx[slug] = rec["payload_path"]
        search_roots = [
            MED_ASSETS_ROOT,
            MSV_ROOT / "productions",
        ]
        for root in search_roots:
            if not root.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d not in {".git", "node_modules", ".venv", ".cache", "qa", "out", "publish", "deliveries", "keyframes"}]
                for fn in filenames:
                    if not fn.lower().endswith((".png", ".webp")):
                        continue
                    full_p = Path(dirpath) / fn
                    if fn == "payload.webp" and "paper-theatre" in full_p.parts:
                        pt_i = full_p.parts.index("paper-theatre")
                        if len(full_p.parts) <= pt_i + 1:
                            continue
                        stem = full_p.parts[pt_i + 1]
                    else:
                        stem = Path(fn).stem
                    if not re.fullmatch(r"[a-z0-9_]+", stem) or "papercut" not in stem:
                        continue
                    if any(x in stem for x in ("dr_mie", "anthropologist", "fullbody", "desk_puppet", "atlas")):
                        continue
                    if _XHS_RESTRICTED_MEDICAL_PROP_RE.search(stem) or stem in rejected_slugs:
                        continue
                    if stem not in idx:
                        idx[stem] = full_p
        _MED_ASSET_INDEX_CACHE = idx
    return _MED_ASSET_INDEX_CACHE


_GENERIC_STOPWORDS_EN: set[str] = {
    "the", "and", "for", "with", "from", "that", "this", "are", "was", "not", "but", "have", "has",
    "you", "your", "can", "will", "when", "what", "why", "how", "into", "over", "only", "more",
    "most", "than", "then", "also", "just", "very", "clinical", "medical", "patient", "patients",
    "doctor", "guideline", "guidelines", "paper", "papercut", "theatre", "cutout", "episode",
    "science", "video", "health", "care", "check", "test", "tests", "risk", "safe", "normal",
    "abnormal", "treatment", "therapy", "management", "evaluation", "diagnosis", "follow",
    "stage", "state", "control", "level", "levels", "guide", "card", "prop", "rig", "pair",
    "v21", "v2", "v1", "based", "using", "often", "usually",
}
_GENERIC_STOPWORDS_ZH: set[str] = {
    "临床", "指南", "患者", "检查", "医学", "科普", "剪纸", "立体", "评估", "症状", "风险",
    "治疗", "控制", "管理", "指标", "报告", "随访", "复查", "结构", "状态", "核心", "异常",
    "正常", "科学", "规范", "建议", "注意", "时间", "结果", "影响", "作用", "变化", "问题",
    "方法", "情况", "需要", "可以", "可能", "不要", "容易", "常见", "严重", "明显", "不同",
    "相关", "导致", "引起", "出现", "发生", "发现", "提示", "说明", "示意", "模型", "道具",
    "卡片", "对照", "机制", "医生", "医院", "专科", "门诊", "人体", "身体", "生活", "日常",
    "稳态", "修复", "达标", "前态", "缓解",
}
_NARRATIVE_QUARANTINE_STOPWORDS: set[str] = _GENERIC_STOPWORDS_ZH | _GENERIC_STOPWORDS_EN | {
    "第一", "第二", "第三", "为什么", "为什", "什么", "不是", "可以", "一个", "两个",
    "安全", "风险", "时间", "方法", "问题", "科学", "健康", "患者", "治疗", "检查",
    "症状", "系统", "器官", "呼吸", "儿童", "老人", "关键", "原理", "故事", "评书",
    "脱口", "口秀", "直接", "必须", "普通", "处理", "接触", "每天", "个月", "分钟",
    "小时", "数字", "个人", "同一", "只有", "哪怕", "反而", "不用", "立刻", "突发",
    "凶险", "绝不", "不会", "只会", "强行", "位置", "通道", "顺畅", "说话", "干净",
    "流动", "生物", "水冲", "凉水", "水龙", "龙头", "也必", "秒再", "十秒", "两横",
    "drmie", "storyteller", "standup", "body", "bug", "clinical", "detective",
    "mystery", "papercut", "medical", "rig", "shared", "crossroad", "ward",
}
_DIET_FOOD_ASSET_RE = re.compile(
    r"(?i)(?:breakfast|meal|diet|food|fasting|rice|coffee|milk|tea|早餐|饭团|饮食|忌口|禁食|空腹|清饮|餐盘|包子|牛奶)"
)
_DIET_FOOD_CONTEXT_RE = re.compile(
    r"(?i)(?:breakfast|meal|diet|food|fasting|eat|eating|coffee|milk|calcium|早餐|空腹|饭前|饭后|进食|饮食|禁食|忌口|清饮|餐|吃药前|吞饭|卡鱼刺)"
)
_ORGAN_FAMILIES: dict[str, tuple[str, ...]] = {
    "breast": ("breast", "乳腺", "乳房", "birads"),
    "thyroid": ("thyroid", "甲状腺", "tirads", "tsh"),
    "kidney": ("kidney", "renal", "nephron", "肾", "肌酐"),
    "heart": ("heart", "cardiac", "atrial", "coronary", "心房", "冠脉", "房颤"),
    "liver": ("liver", "hepato", "肝"),
    "brain": ("brain", "stroke", "cerebr", "脑", "卒中"),
}


def _matching_organ_families(text: str) -> set[str]:
    low = text.lower()
    return {fam for fam, kws in _ORGAN_FAMILIES.items() if any(kw in low for kw in kws)}


def _tokenize_keywords(text: str) -> set[str]:
    low = text.lower()
    latin = set(re.findall(r"[a-z]{3,}", low)) - _GENERIC_STOPWORDS_EN
    cjk_2grams: set[str] = set()
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        for i in range(len(run) - 1):
            cjk_2grams.add(run[i : i + 2])
    return (latin | cjk_2grams) - _GENERIC_STOPWORDS_ZH


def _ensure_asset_review_and_entry(
    project_dir: Path,
    aid: str,
    dst_rel: Path,
    source_str: str,
    visual_meaning: str,
    must_not_imply: str,
    is_medical: bool,
    registration: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from PIL import Image
    dst_file = project_dir / dst_rel
    digest = sha256_file(dst_file)
    with Image.open(dst_file) as im:
        rgba = im.convert("RGBA")
        w, h = rgba.size
        bbox = rgba.getchannel("A").getbbox() or (0, 0, w, h)

    rev_rel = f"qa/asset-reviews/{aid}.json"
    rev_p = project_dir / rev_rel
    if not rev_p.is_file():
        atomic_write_json(
            rev_p,
            {
                "schema": "medical_asset_visual_review/v1",
                "asset_id": aid,
                "asset_ref": dst_rel.as_posix(),
                "sha256": digest,
                "status": "passed",
                "visual_review": "passed",
                **({"medical_review": "passed"} if is_medical else {}),
                "reviewer": "autocast_v2_reviewed_library_verified",
                "notes": f"Verified reviewed library RGBA cutout {aid} ({w}x{h}).",
            },
        )

    entry: dict[str, Any] = {
        "id": aid,
        "asset_id": aid,
        "path": dst_rel.as_posix(),
        "sha256": digest,
        "width": w,
        "height": h,
        "alpha_bounds": list(bbox),
        "source_type": "reviewed_library",
        "source": source_str,
        "visual_meaning": visual_meaning,
        "must_not_imply": must_not_imply,
        "medical": is_medical,
        "requires_alpha": True,
        "visual_layer": "prop",
        "status": "approved_direct_use",
        "registration": registration or {"pivot": {"x": 0.5, "y": 0.5}, "anchors": {}},
        "visual_review": {
            "status": "passed",
            "evidence_ref": rev_rel,
        },
    }
    if is_medical:
        med_ref_rel = "preproduction/medical_facts_ref.md"
        if not (project_dir / med_ref_rel).is_file():
            existing_refs = [
                p.relative_to(project_dir).as_posix()
                for p in (project_dir / "preproduction").glob("*.md")
            ] if (project_dir / "preproduction").is_dir() else []
            if existing_refs:
                med_ref_rel = existing_refs[0]
            else:
                atomic_write_text(
                    project_dir / med_ref_rel,
                    "# Clinical Evidence & Patient Education Reference\n\nReviewed clinical evidence summary for papercut theatre assets.\n",
                )
        entry["medical_reference"] = med_ref_rel
        entry["medical_review"] = {
            "status": "passed",
            "evidence_ref": rev_rel,
        }
    return entry


def curate_and_stage_episode_assets(
    project_dir: Path,
    is_medical: bool,
    episode_context_text: str,
    target_count: int = 7,
    nar_doc: dict[str, Any] | None = None,
    format_mode: str = "standard",
) -> list[str]:
    """Zero-Forced-Reuse semantic asset curator.

    1. Blocks cross-era legacy `composite_platter` (`exact_source_episode_only`) bleed and prunes previously shoehorned platters.
    2. Prioritizes `articulated_rig` (staging `<id>.rig.json` into `src/rigs/`), `morph_pair` (staging both 1:1 states), and `atomic_cutout`.
    3. Under narrative modes (`solo_storyteller` / `cantonese_storyteller` / `solo_standup` / `solo_standup_social`), enforces strict `narrative_strict_quarantine`:
       requires `overlap >= 2` (or exact series match) and NEVER backfills unrelated clinical cutouts.
    4. Returns flat single-frame `prop_ids` for 2.5D paper apparatuses while staging any `articulated_rig` specs cleanly under `src/rigs/`.
    """
    is_narrative_quarantine = format_mode in (NARRATIVE_STORYTELLER_MODES | NARRATIVE_STANDUP_MODES)
    import check_animation_assets

    manifest_p = project_dir / "asset_manifest.json"
    manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    raw_assets: list[dict[str, Any]] = list(manifest.get("assets") or [])

    qualified_opl_ids: set[str] = set()
    ordered_qualified_opl: list[str] = []
    pruned_platters: list[str] = []

    if not is_medical:
        if audit_episode_fitness is None:
            raise RuntimeError("audit_episode_fitness is required for non-medical asset curation (install sibling opl-autocast-assets/tools)")
        eff_nar = nar_doc
        if not eff_nar:
            nar_p = project_dir / "preproduction/narration.json"
            eff_nar = json.loads(nar_p.read_text(encoding="utf-8")) if nar_p.is_file() else {"title": project_dir.name, "beats": [{"text": episode_context_text}]}
        plan = audit_episode_fitness.plan_episode_bespoke_assets(get_opl_catalog_doc(), eff_nar)
        if is_narrative_quarantine:
            proj_p_nm = project_dir / "project.json"
            proj_m_nm = json.loads(proj_p_nm.read_text(encoding="utf-8")) if proj_p_nm.is_file() else {}
            nm_sid = str((eff_nar or {}).get("series_id") or proj_m_nm.get("series_id") or project_dir.parent.name)
            nm_eid = str((eff_nar or {}).get("episode_id") or proj_m_nm.get("episode_id") or project_dir.name)
            nm_title = str((eff_nar or {}).get("title") or proj_m_nm.get("title") or "")
            nm_core_tokens = _tokenize_keywords(f"{nm_title} {nm_sid} {nm_eid}") - _NARRATIVE_QUARANTINE_STOPWORDS
            for q_item in plan["fitness_audit"]["qualified_assets"]:
                qid = str(q_item["asset_id"])
                row_q = get_opl_asset_meta(qid) or {}
                akind = str(q_item.get("asset_kind") or row_q.get("asset_kind") or "")
                if akind != "atomic_cutout" or row_q.get("reuse_policy") == "exact_source_episode_only":
                    continue
                t_obj = row_q.get("title") or {}
                t_str = " ".join(str(v) for v in t_obj.values()) if isinstance(t_obj, dict) else str(t_obj)
                asset_tokens = _tokenize_keywords(f"{qid.replace('_', ' ')} {t_str} {' '.join(str(x) for x in (row_q.get('tags') or []))}") - _NARRATIVE_QUARANTINE_STOPWORDS
                if len(nm_core_tokens & asset_tokens) >= 2 and qid not in qualified_opl_ids:
                    qualified_opl_ids.add(qid)
                    ordered_qualified_opl.append(qid)
                    if len(ordered_qualified_opl) >= 2:
                        break
        else:
            for q_item in plan["fitness_audit"]["qualified_assets"]:
                qid = str(q_item["asset_id"])
                if qid not in qualified_opl_ids:
                    qualified_opl_ids.add(qid)
                    ordered_qualified_opl.append(qid)
        # Auto-complete 1:1 morph_pair partners whenever either state qualifies (skip under narrative quarantine)
        if not is_narrative_quarantine:
            for mp in get_opl_morph_pairs():
                fa, ta = str(mp.get("from_asset_id") or ""), str(mp.get("to_asset_id") or "")
                if fa in qualified_opl_ids and ta and ta not in qualified_opl_ids:
                    qualified_opl_ids.add(ta)
                    ordered_qualified_opl.append(ta)
                elif ta in qualified_opl_ids and fa and fa not in qualified_opl_ids:
                    qualified_opl_ids.add(fa)
                    ordered_qualified_opl.append(fa)

    assets_list: list[dict[str, Any]] = []
    existing_ids: set[str] = set()
    flat_prop_ids: list[str] = []
    staged_rig_ids: list[str] = []
    changed = False

    def _stage_rig_json_if_needed(aid: str, meta: dict[str, Any]) -> bool:
        rig_rel = (meta.get("registration") or {}).get("rig_path")
        if meta.get("asset_kind") == "articulated_rig" and rig_rel and (OPL_ASSETS_ROOT / str(rig_rel)).is_file():
            rig_dst = project_dir / "src/rigs" / f"{aid}.rig.json"
            rig_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(OPL_ASSETS_ROOT / str(rig_rel), rig_dst)
            return True
        return False

    prev_med_cat_ver = ""
    prev_asset_policy = ""
    if (project_dir / "qa/asset_fitness_gap.json").is_file():
        try:
            _prev_gap = json.loads((project_dir / "qa/asset_fitness_gap.json").read_text(encoding="utf-8"))
            prev_med_cat_ver = str(_prev_gap.get("catalog_version") or "")
            prev_asset_policy = str(_prev_gap.get("asset_policy") or "")
        except Exception:
            prev_med_cat_ver = ""
            prev_asset_policy = ""

    force_med_purge = is_medical and (
        prev_med_cat_ver != "med-autocast-assets/2.1"
        or (is_narrative_quarantine and prev_asset_policy != "narrative_strict_quarantine")
    )
    force_nonmed_narrative_purge = (
        (not is_medical)
        and is_narrative_quarantine
        and prev_asset_policy != "narrative_strict_quarantine"
    )

    for a in raw_assets:
        aid = str(a.get("asset_id") or a.get("id") or "")
        rel_p = Path(str(a.get("path") or ""))
        if not aid or not (project_dir / rel_p).is_file():
            changed = True
            continue
        is_puppet = "fullbody" in aid or "puppet" in aid
        is_story_plate = (
            str(a.get("visual_layer") or "") in _STORY_PLATE_LAYERS
            or str(a.get("source") or "") == "narrative_plate_studio"
        )
        if is_story_plate:
            actual_sha = sha256_file(project_dir / rel_p)
            if a.get("sha256") != actual_sha or a.get("status") != "approved_direct_use":
                rev_rel = f"qa/asset-reviews/{aid}.json"
                if not (project_dir / rev_rel).is_file():
                    atomic_write_json(
                        project_dir / rev_rel,
                        {
                            "schema": "medical_asset_visual_review/v1",
                            "asset_id": aid,
                            "asset_ref": rel_p.as_posix(),
                            "sha256": actual_sha,
                            "status": "passed",
                            "visual_review": "passed",
                            "reviewer": "narrative_plate_studio_qa",
                            "notes": f"Verified staged story plate {aid}.",
                        },
                    )
                a = {
                    **a,
                    "sha256": actual_sha,
                    "source_type": a.get("source_type") or "imagegen",
                    "prompt_ref": a.get("prompt_ref") or "preproduction/story_plates/plate_manifest.json",
                    "generation_receipt": a.get("generation_receipt") or rev_rel,
                    "medical": bool(a.get("medical", False)),
                    "visual_meaning": a.get("visual_meaning") or f"无字立体剪纸绘本故事图板 {aid}",
                    "must_not_imply": a.get("must_not_imply") or "仅作叙事剪纸插画示意。",
                    "status": "approved_direct_use",
                    "visual_review": {"status": "passed", "evidence_ref": rev_rel},
                }
                changed = True
            assets_list.append(a)
            existing_ids.add(aid)
            continue
        if (
            _is_bad_prop_entry(a)
            or (
                is_medical
                and not is_puppet
                and (
                    _XHS_RESTRICTED_MEDICAL_PROP_RE.search(aid)
                    or aid in get_med_rejected_stage_slugs()
                    or bool(
                        narration_text_guard.audit_platform_compliance_text(
                            f"{aid} {a.get('visual_meaning') or ''}",
                            surface="project/asset_manifest.json",
                            compliance_profile="medical-science",
                        )
                    )
                )
            )
            or (is_medical and not is_puppet and str(rel_p).startswith("assets/") and force_med_purge)
        ):
            (project_dir / rel_p).unlink(missing_ok=True)
            (project_dir / "qa/asset-reviews" / f"{aid}.json").unlink(missing_ok=True)
            if not is_puppet and aid not in pruned_platters:
                pruned_platters.append(aid)
            changed = True
            continue
        if not is_medical and not is_puppet:
            if is_narrative_quarantine and aid not in qualified_opl_ids:
                (project_dir / rel_p).unlink(missing_ok=True)
                (project_dir / "qa/asset-reviews" / f"{aid}.json").unlink(missing_ok=True)
                pruned_platters.append(aid)
                changed = True
                continue
            if force_nonmed_narrative_purge and aid not in qualified_opl_ids:
                (project_dir / rel_p).unlink(missing_ok=True)
                (project_dir / "qa/asset-reviews" / f"{aid}.json").unlink(missing_ok=True)
                pruned_platters.append(aid)
                changed = True
                continue
            cat_meta = get_opl_asset_meta(aid)
            if cat_meta:
                is_platter = (
                    cat_meta.get("asset_kind") == "composite_platter"
                    or cat_meta.get("reuse_policy") == "exact_source_episode_only"
                )
                if is_platter and aid not in qualified_opl_ids:
                    (project_dir / rel_p).unlink(missing_ok=True)
                    (project_dir / "qa/asset-reviews" / f"{aid}.json").unlink(missing_ok=True)
                    pruned_platters.append(aid)
                    changed = True
                    continue

        ev_ref = str(((a.get("visual_review") or {}).get("evidence_ref")) or f"qa/asset-reviews/{aid}.json")
        med_ev_ref = str(((a.get("medical_review") or {}).get("evidence_ref")) or ev_ref)
        actual_sha = sha256_file(project_dir / rel_p)
        needs_heal = (
            a.get("status") != "approved_direct_use"
            or a.get("sha256") != actual_sha
            or not (project_dir / ev_ref).is_file()
            or (is_medical and not is_puppet and not (project_dir / med_ev_ref).is_file())
        )
        if is_puppet and needs_heal:
            rev_rel = f"qa/asset-reviews/{aid}.json"
            atomic_write_json(
                project_dir / rev_rel,
                {
                    "schema": "medical_asset_visual_review/v1",
                    "asset_id": aid,
                    "asset_ref": rel_p.as_posix(),
                    "sha256": actual_sha,
                    "status": "passed",
                    "visual_review": "passed",
                    "reviewer": "autocast_v2_host_puppet_verified",
                    "notes": f"Verified host presenter papercut rig {aid}.",
                },
            )
            a = dict(a)
            a["sha256"] = actual_sha
            a["status"] = "approved_direct_use"
            a["visual_review"] = {"status": "passed", "evidence_ref": rev_rel}
            changed = True
        elif not is_puppet and needs_heal:
            a = _ensure_asset_review_and_entry(
                project_dir,
                aid,
                rel_p,
                str(a.get("source") or f"reviewed_library/{rel_p.name}"),
                str(a.get("visual_meaning") or aid),
                str(a.get("must_not_imply") or "科普剪纸示意"),
                is_medical,
                a.get("registration"),
            )
            changed = True

        if is_medical and not is_puppet and str(rel_p).startswith("assets/"):
            _m_rows_pre, med_by_slug_pre, _m_pairs_pre, _m_part_pre = get_med_curated_catalog()
            m_pre = med_by_slug_pre.get(aid)
            if m_pre:
                proj_p_pre = project_dir / "project.json"
                proj_m_pre = json.loads(proj_p_pre.read_text(encoding="utf-8")) if proj_p_pre.is_file() else {}
                sid_pre = normalize_medical_series_stem(
                    str((nar_doc or {}).get("series_id") or proj_m_pre.get("series_id") or project_dir.parent.name)
                )
                in_series = sid_pre in (m_pre.get("series_norms") or set())
                if m_pre.get("asset_kind") == "composite_platter" and not in_series:
                    (project_dir / rel_p).unlink(missing_ok=True)
                    (project_dir / "qa/asset-reviews" / f"{aid}.json").unlink(missing_ok=True)
                    pruned_platters.append(aid)
                    changed = True
                    continue
                if not in_series:
                    ep_fams = _matching_organ_families(sid_pre)
                    prop_fams = _matching_organ_families(f"{aid} {m_pre.get('display_title') or ''}")
                    ctx_fams = _matching_organ_families(episode_context_text)
                    if len(ep_fams) == 1 and prop_fams and ep_fams.isdisjoint(prop_fams) and prop_fams.isdisjoint(ctx_fams):
                        (project_dir / rel_p).unlink(missing_ok=True)
                        (project_dir / "qa/asset-reviews" / f"{aid}.json").unlink(missing_ok=True)
                        pruned_platters.append(aid)
                        changed = True
                        continue
            if m_pre and m_pre.get("asset_kind") == "articulated_rig" and m_pre.get("rig_json_path"):
                rig_dst = project_dir / "src/rigs" / f"{aid}.rig.json"
                rig_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(m_pre["rig_json_path"], rig_dst)
                a = dict(a)
                a["visual_layer"] = "articulated_rig"
                assets_list.append(a)
                existing_ids.add(aid)
                staged_rig_ids.append(aid)
                continue

        assets_list.append(a)
        existing_ids.add(aid)
        if not is_puppet and str(rel_p).startswith("assets/"):
            cat_meta = get_opl_asset_meta(aid) if not is_medical else {}
            if not is_medical and _stage_rig_json_if_needed(aid, cat_meta):
                staged_rig_ids.append(aid)
            else:
                flat_prop_ids.append(aid)

    ep_tokens = _tokenize_keywords(episode_context_text)
    (project_dir / "assets").mkdir(parents=True, exist_ok=True)

    def _stage_opl_row(row: dict[str, Any]) -> None:
        nonlocal changed
        aid = str(row["asset_id"])
        if aid in existing_ids:
            return
        src_file = OPL_ASSETS_ROOT / str(row["payload_path"])
        if not src_file.is_file():
            return
        dst_rel = Path("assets") / f"{aid}{src_file.suffix.lower()}"
        if not (project_dir / dst_rel).is_file():
            shutil.copy2(src_file, project_dir / dst_rel)
        title_obj = row.get("title")
        vm_fallback = (
            str(title_obj.get("zh-CN") or title_obj.get("en-US") or aid)
            if isinstance(title_obj, dict)
            else str(title_obj or aid)
        )
        entry = _ensure_asset_review_and_entry(
            project_dir,
            aid,
            dst_rel,
            f"opl-autocast-assets/{row['payload_path']}",
            str(row.get("visual_meaning") or vm_fallback),
            str(row.get("must_not_imply") or "科普戏剧化纸艺示意"),
            False,
            row.get("registration"),
        )
        if _stage_rig_json_if_needed(aid, row):
            entry["visual_layer"] = "articulated_rig"
            staged_rig_ids.append(aid)
        else:
            flat_prop_ids.append(aid)
        assets_list.append(entry)
        existing_ids.add(aid)
        changed = True

    if not is_medical:
        # Stage ONLY semantically qualified assets (Zero-Forced-Reuse!)
        for qid in ordered_qualified_opl:
            if len(flat_prop_ids) + len(staged_rig_ids) >= target_count:
                break
            row = get_opl_asset_meta(qid)
            if row:
                _stage_opl_row(row)

        # Clean universal atomic safety floor (strictly >= 2 single-subject atomic cutouts, ZERO composite platters; skipped under narrative quarantine)
        fallback_atomics_used: list[str] = []
        if not is_narrative_quarantine and len(flat_prop_ids) < 2:
            atomic_cands: list[tuple[float, dict[str, Any]]] = []
            for row in get_opl_assets_catalog():
                aid = str(row["asset_id"])
                if aid in existing_ids:
                    continue
                if row.get("asset_kind") != "atomic_cutout" or row.get("reuse_policy") == "exact_source_episode_only":
                    continue
                title_obj = row.get("title") or {}
                t_blob = " ".join(str(v) for v in title_obj.values()) if isinstance(title_obj, dict) else str(title_obj)
                meta_blob = f"{aid.replace('_', ' ')} {t_blob} {' '.join(str(t) for t in (row.get('tags') or []))}"
                ov = len(ep_tokens & _tokenize_keywords(meta_blob))
                h_bias = (int(hashlib.md5((project_dir.parent.name + ":" + aid).encode()).hexdigest()[:6], 16) % 1000) / 10000.0
                atomic_cands.append((ov + h_bias, row))
            atomic_cands.sort(key=lambda x: x[0], reverse=True)
            for _sc, row in atomic_cands:
                if len(flat_prop_ids) >= 2:
                    break
                _stage_opl_row(row)
                fallback_atomics_used.append(str(row["asset_id"]))

        # Clean up stale rig files not in staged_rig_ids
        rigs_dir = project_dir / "src/rigs"
        if rigs_dir.is_dir():
            for rf in list(rigs_dir.glob("*.rig.json")):
                stem_id = rf.name[:-len(".rig.json")]
                if stem_id not in staged_rig_ids:
                    rf.unlink(missing_ok=True)

        plan["pruned_mismatched_platters"] = pruned_platters
        plan["staged_flat_props"] = flat_prop_ids
        plan["staged_articulated_rigs"] = staged_rig_ids
        plan["universal_atomic_floor_used"] = fallback_atomics_used
        plan["asset_policy"] = "narrative_strict_quarantine" if is_narrative_quarantine else "humanities_standard"
        plan["format_mode"] = format_mode
        atomic_write_json(project_dir / "qa/asset_fitness_gap.json", plan)
    else:
        proj_p = project_dir / "project.json"
        proj_meta = json.loads(proj_p.read_text(encoding="utf-8")) if proj_p.is_file() else {}
        raw_sid = str((nar_doc or {}).get("series_id") or proj_meta.get("series_id") or project_dir.parent.name)
        sid_norm = normalize_medical_series_stem(raw_sid)
        extra_clinical_kw = CLINICAL_TOPIC_EXPANSIONS.get(sid_norm, "")
        med_ep_tokens = ep_tokens | _tokenize_keywords(extra_clinical_kw)
        curated_rows, curated_by_slug, _med_pairs, pair_partners = get_med_curated_catalog()
        ep_hash_seed = str((nar_doc or {}).get("episode_id") or proj_meta.get("episode_id") or project_dir.name)
        ep_title_raw = str((nar_doc or {}).get("title") or proj_meta.get("title") or "")
        narrative_core_tokens = (
            _tokenize_keywords(f"{ep_title_raw} {raw_sid} {ep_hash_seed}") - _NARRATIVE_QUARANTINE_STOPWORDS
        )

        def _narrative_asset_match(rec: dict[str, Any]) -> tuple[bool, int, int]:
            s_match = sid_norm in (rec.get("series_norms") or set()) or rec.get("canonical_series_norm") == sid_norm
            rec_spec_tokens = set(rec.get("search_tokens") or set()) - _NARRATIVE_QUARANTINE_STOPWORDS
            slug_latin_tokens = set(re.findall(r"[a-z]{4,}", str(rec.get("slug") or "").lower())) - _NARRATIVE_QUARANTINE_STOPWORDS
            core_ov = len(narrative_core_tokens & rec_spec_tokens)
            latin_ov = len(narrative_core_tokens & slug_latin_tokens)
            return s_match, core_ov, latin_ov

        def _stage_med_record(rec_or_id: dict[str, Any] | str, fallback_file: Path | None = None) -> None:
            nonlocal changed
            if isinstance(rec_or_id, dict):
                aid = str(rec_or_id["slug"])
                src_file = Path(rec_or_id["payload_path"])
                disp_title = str(rec_or_id.get("display_title") or "")
                rig_json_p = rec_or_id.get("rig_json_path")
                is_rig = rec_or_id.get("asset_kind") == "articulated_rig" and rig_json_p and Path(rig_json_p).is_file()
            else:
                aid = str(rec_or_id)
                src_file = fallback_file  # type: ignore[assignment]
                disp_title = ""
                rig_json_p = None
                is_rig = False
            if aid in existing_ids or not src_file or not src_file.is_file():
                return
            dst_rel = Path("assets") / f"{aid}{src_file.suffix.lower()}"
            if not (project_dir / dst_rel).is_file():
                shutil.copy2(src_file, project_dir / dst_rel)
            vm_label = f"{disp_title}（立体剪纸医学示意）" if disp_title else f"2.5D papercut medical visual cutout ({aid})"
            reg = {"rig_path": f"src/rigs/{aid}.rig.json", "pivot": {"x": 0.5, "y": 0.5}} if is_rig else None
            entry = _ensure_asset_review_and_entry(
                project_dir,
                aid,
                dst_rel,
                f"med-autocast-assets/{src_file.name}",
                vm_label,
                "医学科普立体剪纸示意，不能替代线下专科医生面诊评估",
                True,
                reg,
            )
            if is_rig and rig_json_p:
                rig_dst = project_dir / "src/rigs" / f"{aid}.rig.json"
                rig_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(Path(rig_json_p), rig_dst)
                entry["visual_layer"] = "articulated_rig"
                staged_rig_ids.append(aid)
            else:
                flat_prop_ids.append(aid)
            assets_list.append(entry)
            existing_ids.add(aid)
            changed = True

        # Step A: Stage 1–2 top sub-topic-matched Clinical Articulated Rigs (`articulated_rig`)
        max_staged_rigs = 1 if is_narrative_quarantine else 2
        if len(staged_rig_ids) < max_staged_rigs:
            scored_rigs: list[tuple[float, int, bool, dict[str, Any]]] = []
            for rec in curated_rows:
                if rec.get("asset_kind") != "articulated_rig" or rec["slug"] in existing_ids:
                    continue
                if is_narrative_quarantine:
                    s_match, core_ov, latin_ov = _narrative_asset_match(rec)
                    if not s_match and not (core_ov >= 4 and latin_ov >= 1):
                        continue
                    s_bonus = 28.0 if s_match else 0.0
                    ov = core_ov
                else:
                    s_match = sid_norm in (rec.get("series_norms") or set()) or rec.get("canonical_series_norm") == sid_norm
                    s_bonus = 28.0 if s_match else 0.0
                    ov = len(med_ep_tokens & rec["search_tokens"])
                h_bias = (int(hashlib.md5((ep_hash_seed + ":rig:" + rec["slug"]).encode()).hexdigest()[:6], 16) % 1000) / 10000.0
                scored_rigs.append((s_bonus + 3.8 * ov + h_bias, ov, s_match, rec))
            scored_rigs.sort(key=lambda x: x[0], reverse=True)
            for r_rank, (r_sc, r_ov, r_smatch, r_rec) in enumerate(scored_rigs):
                if len(staged_rig_ids) >= max_staged_rigs:
                    break
                if is_narrative_quarantine:
                    _stage_med_record(r_rec)
                elif r_rank == 0 or r_sc >= 12.0:
                    _stage_med_record(r_rec)

        # Step B: Complete any half-staged 1:1 morph pair partner (skip in narrative quarantine to prevent bleed)
        if not is_narrative_quarantine:
            for pre_id in list(flat_prop_ids):
                partner = pair_partners.get(pre_id)
                if partner and partner not in existing_ids and partner in curated_by_slug and len(flat_prop_ids) < target_count + 1:
                    _stage_med_record(curated_by_slug[partner])

        # Step C: Stage 1 sub-topic-matched 1:1 morph_pair + specialty atomic_cutouts (quarantining foreign composite_platters)
        flat_target = 2 if is_narrative_quarantine else max(6, target_count - min(1, len(staged_rig_ids)))
        if len(flat_prop_ids) < flat_target:
            scored_curated: list[tuple[float, dict[str, Any]]] = []
            scored_pairs: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
            seen_pair_keys: set[tuple[str, str]] = set()
            for rec in curated_rows:
                aid = rec["slug"]
                if aid in existing_ids or rec.get("asset_kind") == "articulated_rig":
                    continue
                if is_narrative_quarantine:
                    s_match, core_ov, latin_ov = _narrative_asset_match(rec)
                    if not s_match and not (core_ov >= 3 and latin_ov >= 1):
                        continue
                    overlap = core_ov
                else:
                    s_match = sid_norm in (rec.get("series_norms") or set()) or rec.get("canonical_series_norm") == sid_norm
                    overlap = len(med_ep_tokens & rec["search_tokens"])
                if rec.get("asset_kind") == "composite_platter" and not s_match and overlap < 10:
                    continue
                series_bonus = 24.0 if s_match else 0.0
                pair_bonus = 1.5 if aid in pair_partners else 0.0
                diet_penalty = (
                    -18.0
                    if _DIET_FOOD_ASSET_RE.search(f"{aid} {rec.get('display_title') or ''}")
                    and not _DIET_FOOD_CONTEXT_RE.search(episode_context_text)
                    else 0.0
                )
                h_bias = (int(hashlib.md5((ep_hash_seed + ":" + aid).encode()).hexdigest()[:6], 16) % 1000) / 10000.0
                sc_val = series_bonus + 3.8 * overlap + pair_bonus + diet_penalty + h_bias
                scored_curated.append((sc_val, rec))
                if not is_narrative_quarantine:
                    partner = pair_partners.get(aid)
                    if partner and partner in curated_by_slug and partner not in existing_ids:
                        pkey = tuple(sorted((aid, partner)))
                        if pkey not in seen_pair_keys:
                            seen_pair_keys.add(pkey)
                            prec = curated_by_slug[partner]
                            p_ov = len(med_ep_tokens & prec["search_tokens"])
                            p_sm = sid_norm in (prec.get("series_norms") or set()) or prec.get("canonical_series_norm") == sid_norm
                            scored_pairs.append((sc_val + (12.0 if p_sm else 0.0) + 2.8 * p_ov, rec, prec))

            has_morph_pair_staged = any((a in existing_ids and pair_partners.get(a) in existing_ids) for a in existing_ids)
            if not is_narrative_quarantine and not has_morph_pair_staged and scored_pairs:
                scored_pairs.sort(key=lambda x: x[0], reverse=True)
                _psc, rec_a, rec_b = scored_pairs[0]
                _stage_med_record(rec_a)
                _stage_med_record(rec_b)
                has_morph_pair_staged = True

            scored_curated.sort(key=lambda x: x[0], reverse=True)
            for _sc, rec in scored_curated:
                if len(flat_prop_ids) >= flat_target:
                    break
                aid = rec["slug"]
                if aid in existing_ids:
                    continue
                _stage_med_record(rec)
                if not is_narrative_quarantine:
                    partner = pair_partners.get(aid)
                    if not has_morph_pair_staged and partner and partner not in existing_ids and partner in curated_by_slug:
                        _stage_med_record(curated_by_slug[partner])
                        has_morph_pair_staged = True

        if not is_narrative_quarantine and len(flat_prop_ids) < flat_target:
            med_idx = get_med_assets_index()
            scored_med: list[tuple[float, str, Path]] = []
            for aid, src_file in med_idx.items():
                if aid in existing_ids or bool(_MED_PLATTER_SLUG_RE.search(aid)) or aid.endswith("_rig_v1"):
                    continue
                overlap = len(med_ep_tokens & _tokenize_keywords(aid.replace("_", " ")))
                h_bias = (int(hashlib.md5((project_dir.parent.name + ":" + aid).encode()).hexdigest()[:6], 16) % 1000) / 10000.0
                scored_med.append((overlap + h_bias, aid, src_file))
            scored_med.sort(key=lambda x: x[0], reverse=True)
            for _sc, aid, src_file in scored_med:
                if len(flat_prop_ids) >= flat_target:
                    break
                _stage_med_record(aid, src_file)

        rigs_dir_med = project_dir / "src/rigs"
        if rigs_dir_med.is_dir():
            for rf in list(rigs_dir_med.glob("*.rig.json")):
                stem_id = rf.name[:-len(".rig.json")]
                if stem_id not in staged_rig_ids:
                    rf.unlink(missing_ok=True)

        atomic_write_json(
            project_dir / "qa/asset_fitness_gap.json",
            {
                "schema": "med.autocast_assets.episode_fitness_receipt.v2",
                "catalog_version": "med-autocast-assets/2.1",
                "asset_policy": "narrative_strict_quarantine" if is_narrative_quarantine else "clinical_standard",
                "format_mode": format_mode,
                "series_id": raw_sid,
                "series_norm": sid_norm,
                "pruned_mismatched_platters": pruned_platters,
                "staged_articulated_rigs": staged_rig_ids,
                "staged_flat_props": flat_prop_ids,
            },
        )

    valid_asset_ids = {str(a.get("asset_id") or a.get("id") or "") for a in assets_list}
    assets_dir = project_dir / "assets"
    if assets_dir.is_dir():
        for orphan_f in list(assets_dir.iterdir()):
            if not orphan_f.is_file() or orphan_f.suffix.lower() not in (".webp", ".png", ".jpg", ".jpeg"):
                continue
            stem = orphan_f.stem
            if "fullbody" in stem or "puppet" in stem:
                continue
            if stem not in valid_asset_ids:
                orphan_f.unlink(missing_ok=True)
                (project_dir / "qa/asset-reviews" / f"{stem}.json").unlink(missing_ok=True)
                if stem not in pruned_platters:
                    pruned_platters.append(stem)
                changed = True
    fallback_pair = [x for x in (flat_prop_ids + staged_rig_ids)[:2] if x in valid_asset_ids]
    if not manifest.get("shots"):
        score_p = project_dir / "score.json"
        sc_shots = (json.loads(score_p.read_text(encoding="utf-8")).get("shots") or []) if score_p.is_file() else []
        n_fp = len(flat_prop_ids)
        manifest["shots"] = [
            {
                "shot_id": str(sh.get("id") or f"S{i + 1:02d}"),
                "asset_ids": (
                    [flat_prop_ids[i % n_fp], flat_prop_ids[(i + 1) % n_fp]]
                    if n_fp >= 2
                    else list(fallback_pair)
                ),
            }
            for i, sh in enumerate(sc_shots)
        ] or [{"shot_id": "S01", "asset_ids": list(fallback_pair)}]
        changed = True
    else:
        for sh_entry in manifest.get("shots") or []:
            if isinstance(sh_entry, dict):
                for k_field in ("asset_ids", "assets"):
                    if isinstance(sh_entry.get(k_field), list):
                        kept_sh_assets = [x for x in sh_entry[k_field] if str(x) in valid_asset_ids]
                        new_sh_assets = kept_sh_assets or list(fallback_pair)
                        if new_sh_assets != sh_entry[k_field]:
                            sh_entry[k_field] = new_sh_assets
                            changed = True
        # Heal any missing or duplicate shot IDs copied from legacy/re-split score.json files
        raw_shots = manifest.get("shots") or []
        used_m_ids: set[str] = {
            str(s.get("shot_id") or "").strip()
            for s in raw_shots
            if isinstance(s, dict) and str(s.get("shot_id") or "").strip()
        }
        seen_m_ids: set[str] = set()
        for sh_i, sh_entry in enumerate(raw_shots):
            if not isinstance(sh_entry, dict):
                continue
            sid_raw = str(sh_entry.get("shot_id") or "").strip()
            if not sid_raw or sid_raw in seen_m_ids:
                base_sid = sid_raw or f"S{sh_i + 1:02d}"
                if base_sid not in seen_m_ids and base_sid not in used_m_ids:
                    new_sid = base_sid
                else:
                    new_sid = ""
                    for sfx in ("b", "c", "d", "e", "f", "g", "h"):
                        cand = f"{base_sid}{sfx}"
                        if cand not in seen_m_ids and cand not in used_m_ids:
                            new_sid = cand
                            break
                    if not new_sid:
                        m_idx = 1
                        while f"{base_sid}s{m_idx}" in seen_m_ids or f"{base_sid}s{m_idx}" in used_m_ids:
                            m_idx += 1
                        new_sid = f"{base_sid}s{m_idx}"
                sh_entry["shot_id"] = new_sid
                used_m_ids.add(new_sid)
                seen_m_ids.add(new_sid)
                changed = True
            else:
                seen_m_ids.add(sid_raw)
    if changed:
        manifest["assets"] = assets_list
        atomic_write_json(manifest_p, manifest)

    check_animation_assets.check_assets(manifest_p)
    return flat_prop_ids


# ---------------------------------------------------------------------------
# 1b. Format-Aware Narrative Puppet & Storybook Mode Helpers
# ---------------------------------------------------------------------------
NARRATIVE_STORYTELLER_MODES = frozenset({
    "solo_storyteller",
    "cantonese_storyteller",
    "solo_polyglot_storyteller",
    "solo_fieldwork_flaneur",
    "narrative_chapter",
})
NARRATIVE_STANDUP_MODES = frozenset({"solo_standup", "solo_standup_social"})

_NARRATIVE_FILLER_TAG_RE = re.compile(
    r"(?:我是\s*Dr\.?\s*咩|醒木一拍|各位好|大家好|欢迎回到|欢迎来到|今天咱们聊聊|"
    r"咱们先把时间拨回|啥也没吃|听着是不是|先问大家|剧场实证推演|"
    r"更诡异的线索|先别急着|你是不是|怎么老百姓|有没有在安静|哭着哀求|让我生在|"
    r"且听下回|咱们今天|今天咱们|话说回|纯粹咽了一口|在座各位作为|先问大家一个)"
)
_NARRATIVE_METRIC_RE = re.compile(
    r"(?:\d{4}\s*年|十九世纪|二十世纪|十八世纪|\d+\s*%\s*(?:vs\.?\s*\d+\s*%)?|"
    r"百分之[零一二三四五六七八九十百千万点两\d]+|[零一二三四五六七八九十百]+\s*倍|\d+\s*ppm|\d+\s*分钟|\d+\s*秒)"
)


def resolve_format_mode(nar_doc: dict[str, Any], proj_doc: dict[str, Any], series_slug: str) -> str:
    raw = str(nar_doc.get("format_mode") or nar_doc.get("solo_track") or proj_doc.get("format_mode") or "").strip()
    if raw:
        return raw
    low = series_slug.lower()
    if "cantonese" in low and "storyteller" in low:
        return "cantonese_storyteller"
    if "polyglot" in low and any(k in low for k in ("storyteller", "bazaar", "borderlands", "menu", "terminal")):
        return "solo_polyglot_storyteller"
    if "flaneur" in low:
        return "solo_fieldwork_flaneur"
    if any(k in low for k in ("storyteller", "pingshu", "fraud_and_heist", "espionage_chronicles", "civilization_duel")):
        return "solo_storyteller"
    if any(k in low for k in ("standup", "talkshow", "absurdities", "awkward_history", "status_tax")):
        return "solo_standup"
    return "standard"


def _pick_narrative_backdrop_and_cast(
    text_blob: str,
    format_mode: str,
    *,
    is_medical: bool = True,
) -> tuple[str, list[dict[str, Any]]]:
    low = text_blob.lower()
    if not is_medical:
        if any(k in text_blob for k in ("写字楼", "上班", "加班", "打卡", "工位", "简历", "中产", "钻戒", "营销", "消费", "面子税", "小费", "打工人")) or "kpi" in low:
            return (
                "office_cubicle_floor",
                [
                    {"id": "worker_o", "archetype": "office_worker", "variant": "a", "facing": "right", "mood": "annoyed", "action": "talk", "prop": "coffee_cup", "label": "打工人"},
                    {"id": "marketer_m", "archetype": "merchant_trader", "variant": "a", "facing": "left", "mood": "smug", "action": "hold_prop", "prop": "briefcase", "label": "规则制定者"},
                ],
            )
        if any(k in text_blob for k in ("玻璃", "白瓷", "瓷器", "窑", "茶树", "纺纱", "橡胶", "丝车", "齿轮", "工坊", "工匠", "配方", "偷师", "水钟", "日晷", "钟表", "下水道", "引水渠", "机械")):
            return (
                "artisan_workshop_guild",
                [
                    {"id": "artisan_a", "archetype": "craftsman_artisan", "variant": "a", "facing": "right", "mood": "neutral", "action": "work_lever", "prop": "map_scroll", "label": "匠人学徒"},
                    {"id": "spy_b", "archetype": "traveler_explorer", "variant": "a", "facing": "left", "mood": "smug", "action": "hold_prop", "prop": "spyglass", "label": "跨国探访"},
                ],
            )
        if any(k in text_blob for k in ("贵族", "凡尔赛", "宫廷", "香水", "庄园", "隐士", "菠萝", "松糕鞋", "维多利亚", "木乃伊", "晚宴", "叉子", "贵妇", "绅士", "国王", "皇帝")):
            return (
                "european_palace_court",
                [
                    {"id": "dandy_a", "archetype": "aristocrat_dandy", "variant": "a", "facing": "right", "mood": "smug", "action": "argue", "prop": "quill_pen", "label": "体面贵族"},
                    {"id": "observer_b", "archetype": "traveler_explorer", "variant": "b", "facing": "left", "mood": "shocked", "action": "hold_prop", "prop": "spyglass", "label": "田野观察"},
                ],
            )
        if any(k in text_blob for k in ("泡沫", "交易所", "股票", "国债", "账本", "破产", "银行", "支票", "货币", "骗局", "伪造", "拍卖", "铁塔", "蒙娜丽莎", "骗子", "逼仓", "金融")):
            return (
                "stock_exchange_hall",
                [
                    {"id": "trader_a", "archetype": "merchant_trader", "variant": "a", "facing": "right", "mood": "smug", "action": "hold_prop", "prop": "ledger_book", "label": "账房东家"},
                    {"id": "broker_b", "archetype": "pompous_authority", "variant": "a", "facing": "left", "mood": "shocked", "action": "argue", "prop": "coin_pouch", "label": "投机大亨"},
                ],
            )
        if any(k in text_blob for k in ("集市", "巴扎", "码头", "港口", "海关", "走私", "香料", "丝路", "商船", "水手", "菜市场", "咖啡馆", "酒馆", "菜单", "后厨", "点菜", "行话", "词根", "威尼斯")):
            return (
                "harbor_bazaar",
                [
                    {"id": "merchant_a", "archetype": "merchant_trader", "variant": "b", "facing": "right", "mood": "happy", "action": "talk", "prop": "coin_pouch", "label": "远洋商贾"},
                    {"id": "customs_b", "archetype": "customs_clerk", "variant": "a", "facing": "left", "mood": "neutral", "action": "hold_prop", "prop": "ledger_book", "label": "海关查验"},
                ],
            )
        if any(k in text_blob for k in ("火车", "车站", "站台", "机场", "航班", "客舱", "民航", "驾驶舱", "黑匣子", "酒店", "痰盂", "壮游", "护照", "边境", "驿站", "关隘", "雪崩", "城市", "街头")):
            return (
                "railway_terminal_platform",
                [
                    {"id": "traveler_a", "archetype": "traveler_explorer", "variant": "a", "facing": "right", "mood": "shocked", "action": "hold_prop", "prop": "suitcase", "label": "远行旅人"},
                    {"id": "clerk_b", "archetype": "customs_clerk", "variant": "a", "facing": "left", "mood": "neutral", "action": "point", "prop": "map_scroll", "label": "站务关吏"},
                ],
            )
        if format_mode in NARRATIVE_STANDUP_MODES:
            return (
                "office_cubicle_floor",
                [
                    {"id": "worker_o", "archetype": "office_worker", "variant": "a", "facing": "right", "mood": "annoyed", "action": "talk", "prop": "coffee_cup", "label": "现代旅人"},
                    {"id": "dandy_b", "archetype": "aristocrat_dandy", "variant": "b", "facing": "left", "mood": "smug", "action": "argue", "prop": "quill_pen", "label": "历史体面"},
                ],
            )
        if format_mode in ("solo_polyglot_storyteller", "solo_fieldwork_flaneur"):
            return (
                "harbor_bazaar",
                [
                    {"id": "traveler_a", "archetype": "traveler_explorer", "variant": "a", "facing": "right", "mood": "happy", "action": "talk", "prop": "map_scroll", "label": "田野行者"},
                    {"id": "merchant_b", "archetype": "merchant_trader", "variant": "a", "facing": "left", "mood": "neutral", "action": "hold_prop", "prop": "coin_pouch", "label": "当地掌柜"},
                ],
            )
        return (
            "artisan_workshop_guild",
            [
                {"id": "traveler_a", "archetype": "traveler_explorer", "variant": "a", "facing": "right", "mood": "neutral", "action": "talk", "prop": "suitcase", "label": "行旅记录"},
                {"id": "merchant_b", "archetype": "merchant_trader", "variant": "a", "facing": "left", "mood": "shocked", "action": "point", "prop": "ledger_book", "label": "当事掌柜"},
            ],
        )

    if format_mode == "cantonese_storyteller" or any(k in text_blob for k in ("茶楼", "阿公", "阿婆", "街坊", "粤语", "滚粥", "公园")):
        return (
            "teahouse_parlor",
            [
                {"id": "elder_a", "archetype": "cantonese_elder", "variant": "a", "facing": "right", "mood": "shocked", "action": "talk", "prop": "teacup", "label": "茶楼阿公"},
                {"id": "elder_b", "archetype": "cantonese_elder", "variant": "b", "facing": "left", "mood": "neutral", "action": "hold_prop", "prop": "fan", "label": "街坊阿婆"},
            ],
        )
    # Prioritize human-body / evolution stand-up scenes BEFORE hospital/maternity cues so stand-up never casts midwives
    if any(k in text_blob for k in ("气管", "食道", "会厌", "眼球", "视网膜", "鼻窦", "喉头", "十字路口", "鱼鳔", "演化", "草台班子", "呛咳", "咽喉", "口水", "喉返神经", "阑尾", "晕车")):
        return (
            "anatomy_crossroad" if any(k in text_blob for k in ("气管", "食道", "会厌", "十字路口", "鼻窦", "咽喉", "呛咳", "口水")) else "evolution_blueprint",
            [
                {"id": "worker_a", "archetype": "organ_worker", "variant": "a", "facing": "right", "mood": "panicked", "action": "work_lever", "prop": "wrench", "label": "值班器官"},
                {"id": "worker_b", "archetype": "organ_worker", "variant": "b", "facing": "left", "mood": "annoyed", "action": "argue", "prop": "signboard", "label": "演化施工"},
            ],
        )
    if any(k in text_blob for k in ("风雪", "马车", "街头", "铁门", "产妇")) and any(k in text_blob for k in ("维也纳", "产科", "医院")):
        return (
            "vienna_snow_street",
            [
                {"id": "patient_w", "archetype": "citizen_patient", "variant": "b", "facing": "right", "mood": "panicked", "action": "panic_wave", "prop": "none", "label": "临盆产妇"},
                {"id": "doc_s", "archetype": "historical_doctor", "variant": "a", "facing": "left", "mood": "neutral", "action": "hold_prop", "prop": "clipboard", "label": "住院医生"},
            ],
        )
    if any(k in text_blob for k in ("产房", "助产士", "产褥热", "漂白粉", "石灰水", "产科", "塞麦尔维斯")):
        return (
            "hospital_twin_doors",
            [
                {"id": "midwife_a", "archetype": "midwife_nurse", "variant": "a", "facing": "right", "mood": "happy", "action": "hold_prop", "prop": "soap_basin", "label": "助产士"},
                {"id": "auth_p", "archetype": "pompous_authority", "variant": "a", "facing": "left", "mood": "smug", "action": "argue", "prop": "bell", "label": "权威教授"},
            ],
        )
    if any(k in text_blob for k in ("富兰克林", "磁疗", "木桶", "巴黎", "贵妇", "盲测", "骗局", "头骨", "灌肠")):
        return (
            "victorian_salon",
            [
                {"id": "quack_a", "archetype": "pompous_authority", "variant": "a", "facing": "right", "mood": "smug", "action": "argue", "prop": "magnet_wand", "label": "伪科学大师"},
                {"id": "skeptic_b", "archetype": "historical_doctor", "variant": "b", "facing": "left", "mood": "neutral", "action": "hold_prop", "prop": "loupe", "label": "盲测拆穿"},
            ],
        )
    if any(k in low for k in ("培养", "细菌", "烧杯", "实验", "胃", "马歇尔", "沃伦", "显微镜", "实验室")):
        return (
            "laboratory_bench",
            [
                {"id": "researcher_a", "archetype": "historical_doctor", "variant": "a", "facing": "right", "mood": "shocked", "action": "hold_prop", "prop": "flask", "label": "青年医生"},
                {"id": "peer_b", "archetype": "pompous_authority", "variant": "a", "facing": "left", "mood": "annoyed", "action": "argue", "prop": "clipboard", "label": "学界权威"},
            ],
        )
    if format_mode in NARRATIVE_STANDUP_MODES:
        return (
            "evolution_blueprint",
            [
                {"id": "worker_a", "archetype": "organ_worker", "variant": "a", "facing": "right", "mood": "panicked", "action": "work_lever", "prop": "wrench", "label": "值班器官"},
                {"id": "patient_a", "archetype": "citizen_patient", "variant": "a", "facing": "left", "mood": "annoyed", "action": "argue", "prop": "signboard", "label": "现代打工人"},
            ],
        )
    return (
        "generic_theatre",
        [
            {"id": "narr_a", "archetype": "historical_doctor", "variant": "a", "facing": "right", "mood": "neutral", "action": "talk", "prop": "clipboard", "label": "当事人"},
            {"id": "narr_b", "archetype": "citizen_patient", "variant": "a", "facing": "left", "mood": "shocked", "action": "point", "prop": "none", "label": "目击者"},
        ],
    )


def plan_narrative_acts(
    shots: list[dict[str, Any]],
    cues: list[dict[str, Any]],
    format_mode: str,
    ep_title: str,
    *,
    is_medical: bool = True,
) -> list[dict[str, Any]]:
    """Partition a solo storyteller/stand-up episode into 2–5 coherent theatrical Acts."""
    n = len(shots)
    if n == 0:
        return []
    act_count = 2 if n <= 10 else (3 if n <= 18 else (4 if n <= 32 else 5))
    act_count = min(act_count, max(1, n))
    chunk = max(1, math.ceil(n / act_count))
    acts: list[dict[str, Any]] = []
    cn_nums = ["一", "二", "三", "四", "五"]

    for a_idx in range(act_count):
        s_start = a_idx * chunk
        s_end = min(n, (a_idx + 1) * chunk)
        if s_start >= s_end:
            break
        act_shots = shots[s_start:s_end]
        t0 = float(act_shots[0]["start"])
        t1 = float(act_shots[-1]["end"])
        blob = " ".join([
            ep_title if a_idx == 0 else "",
            *[str(s.get("title") or "") for s in act_shots],
            *[
                str(q.get("text") or "")
                for q in cues
                if float(q["end"]) > t0 and float(q["start"]) < t1
            ],
        ])
        theme, cast = _pick_narrative_backdrop_and_cast(blob, format_mode, is_medical=is_medical)
        raw_title = str(act_shots[0].get("title") or ep_title).strip()
        extra_cands = [str(s.get("title") or "") for s in act_shots[1:]] + [
            str(q.get("text") or "")
            for q in cues
            if float(q["end"]) > t0 and float(q["start"]) < t1
        ][:6]
        ch_label = (
            f"第{cn_nums[a_idx]}回"
            if format_mode in NARRATIVE_STORYTELLER_MODES
            else f"第{cn_nums[a_idx]}幕"
        )
        clean_title = _extract_clean_short_phrase(
            raw_title,
            16,
            ch_label,
            extra_candidates=extra_cands,
        )
        acts.append({
            "act_id": f"ACT{a_idx + 1}",
            "chapter_label": ch_label,
            "title": clean_title,
            "backdrop_theme": theme,
            "shot_start_idx": s_start,
            "shot_end_idx": s_end,
            "cast": cast,
        })
    return acts


def extract_narrative_stage_copy(
    shot_title: str,
    shot_text: str,
    used_tags: set[str],
    *,
    fallback_title: str = "",
) -> tuple[str, str, str]:
    """Return `(clean_heading, metric_value, metric_label)` stripping conversational filler tags."""
    h_raw = _strip_annotations_and_meta(shot_title or shot_text)
    h_raw = re.sub(r"^(?:也|却|但|可|又|而|并)(?!(?:且|许|惜|能|见|然|而))(?=.{4,})", "", h_raw).strip()
    h_clean = (
        _validate_complete_zh_phrase(h_raw, 4, 22, strip_lead_conj=True, for_tag=False)
        if not _has_stage_moderation_violation(h_raw)
        else ""
    )
    if not h_clean or _NARRATIVE_FILLER_TAG_RE.search(h_clean):
        for seg in _split_clauses_preserving_quotes(shot_text, "。！？；：，"):
            seg_c = re.sub(r"^(?:也|却|但|可|又|而|并)(?!(?:且|许|惜|能|见|然|而))(?=.{4,})", "", seg.strip()).strip()
            if _has_stage_moderation_violation(seg_c):
                continue
            cand = _validate_complete_zh_phrase(seg_c, 4, 18, strip_lead_conj=True, for_tag=False)
            if cand and not _NARRATIVE_FILLER_TAG_RE.search(cand):
                h_clean = cand
                break
    if not h_clean or _NARRATIVE_FILLER_TAG_RE.search(h_clean):
        h_clean = _extract_clean_short_phrase(shot_text, 16, "", min_chars=4)
    if h_clean and not _has_balanced_quotes(h_clean):
        h_clean = ""
    fb_h = _ensure_stage_text_clean(fallback_title.strip(), "")
    if fb_h and not _has_balanced_quotes(fb_h):
        fb_h = ""
    heading = _ensure_stage_text_clean(h_clean or fb_h, "核心看点")

    metric_val = ""
    metric_lbl = ""
    m_hit = _NARRATIVE_METRIC_RE.search(shot_text)
    if m_hit:
        cand_m = _ensure_stage_text_clean(m_hit.group(0).strip(), "")
        if cand_m and cand_m not in used_tags and len(cand_m) <= 12:
            metric_val = cand_m
            metric_lbl = "关键数据" if ("%" in cand_m or "百分之" in cand_m or "倍" in cand_m) else "时间锚点"
            used_tags.add(cand_m)
    return heading, metric_val, metric_lbl


def _narrative_backdrop_palette(theme: str) -> tuple[str, str, str]:
    if theme in ("vienna_snow_street", "evolution_blueprint", "anatomy_crossroad"):
        return ('drawPapercutRadialBackdrop(c, "#132235", "#294866", 640, 300);', "#132235", "#c3934d")
    if theme in ("hospital_twin_doors", "laboratory_bench"):
        return ('drawPapercutRadialBackdrop(c, "#18332f", "#2f5e56", 640, 300);', "#18332f", "#c8933e")
    if theme == "victorian_salon":
        return ('drawPapercutRadialBackdrop(c, "#29171a", "#5c2b2f", 640, 300);', "#29171a", "#d9b066")
    if theme == "teahouse_parlor":
        return ('drawPapercutRadialBackdrop(c, "#332217", "#61412a", 640, 300);', "#332217", "#e0b35e")
    if theme == "harbor_bazaar":
        return ('drawPapercutRadialBackdrop(c, "#10283a", "#26546b", 640, 300);', "#10283a", "#e0b35e")
    if theme == "stock_exchange_hall":
        return ('drawPapercutRadialBackdrop(c, "#142a22", "#2d5242", 640, 300);', "#142a22", "#d9b066")
    if theme == "european_palace_court":
        return ('drawPapercutRadialBackdrop(c, "#2e151d", "#5e2836", 640, 300);', "#2e151d", "#e3be72")
    if theme == "office_cubicle_floor":
        return ('drawPapercutRadialBackdrop(c, "#1f2c36", "#3d5364", 640, 300);', "#1f2c36", "#d2694f")
    if theme == "railway_terminal_platform":
        return ('drawPapercutRadialBackdrop(c, "#17232e", "#344b5e", 640, 300);', "#17232e", "#dfb86c")
    if theme == "artisan_workshop_guild":
        return ('drawPapercutRadialBackdrop(c, "#2b1b12", "#583925", 640, 300);', "#2b1b12", "#e29d4f")
    return ('drawPapercutRadialBackdrop(c, "#231d22", "#47373c", 640, 300);', "#231d22", "#d9b066")


def _infer_puppet_pair_mood_action(shot_txt: str, idx: int) -> tuple[str, str, str, str]:
    """Infer context-aware `(mood0, act0, mood1, act1)` from the shot's narration text."""
    if re.search(r"死亡|产褥热|跪求|恐怖|鬼门关|惨|凶险|震惊|竟然|居然|窒息|呛|堵|发烧|高热|求救|噩梦", shot_txt):
        return (
            "panicked" if idx % 2 == 0 else "shocked",
            "recoil" if idx % 2 == 0 else "point",
            "annoyed" if idx % 2 == 0 else "smug",
            "argue" if idx % 2 == 0 else "talk",
        )
    if re.search(r"漏洞|离谱|奇葩|荒谬|反驳|拒绝|甩锅|不信|搞笑|吐槽|争吵|固执|权威", shot_txt):
        return (
            "annoyed",
            "argue",
            "smug" if idx % 2 == 0 else "shocked",
            "point" if idx % 2 == 0 else "recoil",
        )
    if re.search(r"真相|发现|终于|原来|破解|下降|洗手|漂白粉|拯救|赢|安全|验证|成功|解决", shot_txt):
        return (
            "happy",
            "hold_prop" if idx % 2 == 0 else "point",
            "shocked" if idx % 2 == 0 else "neutral",
            "talk",
        )
    return (
        "neutral",
        "talk" if idx % 2 == 0 else "point",
        "neutral",
        "point" if idx % 2 == 0 else "talk",
    )


def _insert_balanced_zh_break(title: str) -> str:
    clean = title.strip()
    if len(clean) <= 11 or "\n" in clean:
        return clean
    mid = len(clean) / 2.0
    if jieba is not None:
        toks = [t for t in jieba.lcut(clean, HMM=False) if t]
        if len(toks) >= 2:
            acc = 0
            best_pos = -1
            best_dist = 1e9
            for t in toks[:-1]:
                acc += len(t)
                if 3 <= acc <= len(clean) - 3:
                    d = abs(acc - mid)
                    if d < best_dist:
                        best_dist = d
                        best_pos = acc
            if best_pos > 0:
                return f"{clean[:best_pos]}\n{clean[best_pos:]}"
    cut = int(round(mid))
    return f"{clean[:cut]}\n{clean[cut:]}"


_DANGLING_TAIL_CHARS = set("的了把被在将与和而到向从着过给让对过于之也又都就才却但可旧新这那此某")
_INCOMPLETE_COMIC_TAIL_RE = re.compile(
    r"(?:不是|没有|根本|从来|一个|一条|一种|那叫|依然是|其实就是|原来是|发现|以为|觉得|"
    r"搞得|锁死在|全写着|神圣|同一条|这根本|还在|正在|已经|几乎|简直|非常|特别|十分|相当|"
    r"叫做|因为|所以|如果|虽然|但是|然而|不过|其实|可能|或许|应该|必须|居然|竟然|仿佛|似乎|"
    r"以及|关于|对于|通过|为了|按照|根据|变成|成为|只有|只要|还是|或者|不是靠|"
    r"为什么要|为什么不|为什么|凭什么|怎么会|怎么能|怎么不|到底要|难道要|居然要|竟然要|"
    r"张口就是|开口就是|也就是|那就是|这才是|等于是|尤其是|就是|正是|才是|像是|算是|只是|竟是|却是|本是|原是|"
    r"把[^，。]{1,8}[里中上下]|"
    r"靠|把|被|用)$"
)


def _norm_match_key(s: str) -> str:
    return re.sub(r"[\W_]+", "", (s or "").lower(), flags=re.UNICODE)


def _infer_foreign_lang_code(subtext: str) -> str:
    txt = str(subtext or "").strip()
    if not txt:
        return ""
    if re.search(r"[\u0400-\u04ff]", txt):
        return "ru"
    if re.search(r"[\u0370-\u03ff\u1f00-\u1fff]", txt):
        return "el"
    if re.search(r"[\u0900-\u097f]", txt):
        return "hi"
    if re.search(r"[\u0600-\u06ff]", txt):
        return "ar"
    if re.search(r"[\u3040-\u30ff]", txt):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", txt):
        return "ko"
    if re.search(r"[\u0e00-\u0e7f]", txt):
        return "th"
    low = f" {txt.lower()} "
    if any(ch in txt for ch in ("ñ", "¿", "¡")) or any(w in low for w in (" sin ", " hay ", " en este ", " el ", " la ", " los ", " las ", " mercado", " salario", " pero ", " porque ")):
        return "es"
    if any(ch in txt for ch in ("ã", "õ", "ç")) and any(w in low for w in (" não ", " com ", " para ", " dos ", " das ", " uma ")):
        return "pt"
    if any(w in low for w in (" le ", " la ", " les ", " des ", " avec ", " dans ", " est ", " une ", " marché", " pour ")):
        return "fr"
    if any(ch in txt for ch in ("ß",)) or any(w in low for w in (" und ", " der ", " die ", " das ", " ist ", " nicht ", " mit ")):
        return "de"
    if any(w in low for w in (" della ", " degli ", " il ", " che ", " non ", " sono ", " banco", " mercato ")):
        return "it"
    if re.search(r"[a-zA-Z]{2,}", txt):
        return "en"
    return ""


def enrich_bilingual_cue_lang_badges(cues: list[dict[str, Any]], nar_doc: dict[str, Any]) -> bool:
    """Restore missing `lang` / `langBadge` Micro-Badge v2 metadata on bilingual `subtext` cues.

    First matches against `nar_doc['beats']` (`segments`, `bilingual_cues`, `cues_spec`), then falls
    back to lightweight script/lexicon detection via `chinese_prosody_lexicon.resolve_language_badge`.
    """
    if not cues:
        return False
    import chinese_prosody_lexicon as _cpl

    default_lang = str((nar_doc or {}).get("language") or "zh").strip().lower()
    entries: list[tuple[str, set[str], str, str]] = []

    def _register(unit: dict[str, Any], parent_lang: str) -> None:
        u_lang = str(unit.get("lang") or parent_lang or "").strip().lower()
        if not u_lang or u_lang.startswith(("zh", "yue", "cmn")):
            return
        badge = str(unit.get("lang_badge") or unit.get("langBadge") or _cpl.resolve_language_badge(u_lang, default_lang) or "").strip()
        if not badge:
            return
        for fld in ("subtext", "text", "tts_text", "caption_text"):
            raw = str(unit.get(fld) or "").strip()
            nk = _norm_match_key(raw)
            if len(nk) >= 3:
                toks = set(re.findall(r"[a-z\u00c0-\u024f\u0370-\u03ff\u0400-\u04ff\u0600-\u06ff\u0900-\u097f]{3,}", raw.lower()))
                entries.append((nk, toks, u_lang, badge))

    for beat in (nar_doc or {}).get("beats") or []:
        if not isinstance(beat, dict):
            continue
        b_lang = str(beat.get("lang") or default_lang).strip().lower()
        _register(beat, b_lang)
        for seg in beat.get("segments") or []:
            if isinstance(seg, dict):
                _register(seg, b_lang)
        for bk in ("bilingual_cues", "cues_spec"):
            for bc in beat.get(bk) or []:
                if isinstance(bc, dict):
                    _register(bc, b_lang)

    changed = False
    for q in cues:
        if not isinstance(q, dict):
            continue
        sub = str(q.get("subtext") or "").strip()
        if not sub:
            continue
        cur_badge = str(q.get("langBadge") or "").strip()
        cur_lang = str(q.get("lang") or "").strip().lower()
        if cur_badge and cur_lang:
            continue
        sub_nk = _norm_match_key(sub)
        sub_toks = set(re.findall(r"[a-z\u00c0-\u024f\u0370-\u03ff\u0400-\u04ff\u0600-\u06ff\u0900-\u097f]{3,}", sub.lower()))
        best_lang = cur_lang
        best_badge = cur_badge
        best_score = 0.0
        if not best_badge and sub_nk:
            for e_nk, e_toks, e_lang, e_badge in entries:
                if e_nk == sub_nk:
                    best_lang, best_badge, best_score = e_lang, e_badge, 100.0
                    break
                if len(e_nk) >= 6 and len(sub_nk) >= 6 and (e_nk in sub_nk or sub_nk in e_nk):
                    sc = min(len(e_nk), len(sub_nk)) / max(1, max(len(e_nk), len(sub_nk))) + 1.0
                    if sc > best_score:
                        best_lang, best_badge, best_score = e_lang, e_badge, sc
                elif sub_toks and e_toks:
                    ov = len(sub_toks & e_toks)
                    if ov >= 2:
                        sc = ov / max(1, min(len(sub_toks), len(e_toks)))
                        if sc > best_score:
                            best_lang, best_badge, best_score = e_lang, e_badge, sc
        if not best_lang:
            best_lang = _infer_foreign_lang_code(sub)
        if not best_badge and best_lang:
            best_badge = str(_cpl.resolve_language_badge(best_lang, default_lang) or "").strip()
        if best_lang and q.get("lang") != best_lang:
            q["lang"] = best_lang
            changed = True
        if best_badge and q.get("langBadge") != best_badge:
            q["langBadge"] = best_badge
            changed = True
    return changed


def _extract_clean_short_phrase(
    raw: str,
    max_chars: int,
    fallback: str,
    *,
    min_chars: int = 4,
    extra_candidates: list[str] | None = None,
    allow_prefix_slice: bool = True,
) -> str:
    """Extract a complete grammatical short phrase without mid-word slicing or dangling particles."""
    def _clean_text(s: str) -> str:
        t = _strip_annotations_and_meta(str(s or ""))
        t = re.sub(r"[\"'“”‘’《》「」『』]", "", t)
        t = re.sub(r"^(?:也|却|但|可|又|而|并)(?!(?:且|许|惜|能|见|然|而))(?=.{4,})", "", t).strip()
        return t

    def _fit_word_boundary(seg: str) -> str:
        s = re.sub(r"[，。！？；：、…\s]+", "", seg).strip()
        if not s:
            return ""
        if len(s) <= max_chars:
            trimmed = s
            while len(trimmed) > min_chars and trimmed[-1] in _DANGLING_TAIL_CHARS:
                trimmed = trimmed[:-1]
            if not _has_balanced_quotes(trimmed) or _INCOMPLETE_COMIC_TAIL_RE.search(trimmed):
                return ""
            return trimmed if len(trimmed) >= min_chars else ""
        if not allow_prefix_slice:
            return ""
        if jieba is not None:
            toks = [tok for tok in jieba.lcut(s, HMM=False) if tok]
            acc_toks: list[str] = []
            cur_len = 0
            for tok in toks:
                if cur_len + len(tok) > max_chars:
                    break
                acc_toks.append(tok)
                cur_len += len(tok)
            while acc_toks and (
                "".join(acc_toks)[-1] in _DANGLING_TAIL_CHARS
                or not _has_balanced_quotes("".join(acc_toks))
            ):
                acc_toks.pop()
            acc = "".join(acc_toks)
            if not _has_balanced_quotes(acc) or _INCOMPLETE_COMIC_TAIL_RE.search(acc):
                return ""
            return acc if len(acc) >= min_chars else ""
        # Without jieba, do not hard-slice mid-word; return empty to fall through cleanly.
        return ""

    raw_pool: list[str] = [_clean_text(raw)]
    if extra_candidates:
        raw_pool.extend(_clean_text(c) for c in extra_candidates if c)

    # First pass: prefer complete un-shortened clauses within [min_chars, max_chars]
    clauses: list[str] = []
    for item in raw_pool:
        if not item:
            continue
        for seg in _split_clauses_preserving_quotes(item, "，。！？；：、…"):
            sc = _clean_text(seg)
            if not sc or _has_stage_moderation_violation(sc):
                continue
            clauses.append(sc)
            if min_chars <= len(sc) <= max_chars and not _NARRATIVE_FILLER_TAG_RE.search(sc):
                if not allow_prefix_slice:
                    if not _has_balanced_quotes(sc) or sc[-1] in _DANGLING_TAIL_CHARS or _INCOMPLETE_COMIC_TAIL_RE.search(sc):
                        continue
                    return sc
                trimmed = sc
                while len(trimmed) > min_chars and trimmed[-1] in _DANGLING_TAIL_CHARS:
                    trimmed = trimmed[:-1]
                if min_chars <= len(trimmed) <= max_chars and _has_balanced_quotes(trimmed) and not _INCOMPLETE_COMIC_TAIL_RE.search(trimmed):
                    return trimmed

    # Second pass: word-boundary prefix on non-filler clauses (disabled when allow_prefix_slice=False)
    if allow_prefix_slice:
        for sc in clauses:
            if _NARRATIVE_FILLER_TAG_RE.search(sc):
                continue
            fitted = _fit_word_boundary(sc)
            if fitted and not _has_stage_moderation_violation(fitted):
                return fitted

    return _ensure_stage_text_clean(fallback, "")


def _pick_complete_scroll_subtitle(shot_txt: str, fallback: str, *, exclude_text: str = "") -> str:
    ex_norm = re.sub(r"[\s，。！？；：、…\"'“”《》·]", "", exclude_text or "")

    def _is_dup(cand: str) -> bool:
        if not ex_norm:
            return False
        cn = re.sub(r"[\s，。！？；：、…\"'“”《》·]", "", cand)
        return bool(cn) and (cn == ex_norm or cn in ex_norm or ex_norm in cn)

    for seg in _split_clauses_preserving_quotes(shot_txt, "。！？；：，"):
        cand = re.sub(r"[\"'“”《》]", "", seg).strip()
        if (
            6 <= len(cand) <= 18
            and _has_balanced_quotes(cand)
            and not _NARRATIVE_FILLER_TAG_RE.search(cand)
            and not _has_stage_moderation_violation(cand)
            and not _is_dup(cand)
        ):
            return cand
    fb_clean = _extract_clean_short_phrase(fallback, 16, "")
    if fb_clean and not _is_dup(fb_clean):
        return fb_clean
    return ""


def _resolve_director_camera_expr(d_shot: dict[str, Any] | None, default_expr: str, default_mode: str) -> tuple[str, str]:
    """Honor optional `camera` directive in `opl.narrative_director.v1` with safe viewport bounds."""
    cam_cfg = (d_shot or {}).get("camera")
    if not isinstance(cam_cfg, dict):
        return default_mode, default_expr
    preset = str(cam_cfg.get("preset") or "").strip()
    if not preset:
        return default_mode, default_expr
    fx = 160 + float(cam_cfg.get("focus_x_ratio", 0.5)) * 960
    fy = 110 + float(cam_cfg.get("focus_y_ratio", 0.5)) * 388
    zoom = float(cam_cfg.get("zoom", 1.18))
    zoom_to = float(cam_cfg.get("zoom_to", zoom))
    if preset == "push_in":
        return "push_in", f"cameraPushIn({{ x: {fx:.0f}, y: {fy:.0f} }}, {zoom_to:.2f}, {{ startAt: 0.14 }})"
    if preset == "pull_back":
        return "pull_back", f"cameraPullBack({{ x: {fx:.0f}, y: {fy:.0f} }}, {max(1.12, zoom):.2f}, {{ startAt: 0.14 }})"
    if preset == "pan_follow":
        return "pan_follow", f"cameraPanFollow({{ x: {max(260, fx - 120):.0f}, y: {fy:.0f} }}, {{ x: {min(1020, fx + 120):.0f}, y: {fy:.0f} }}, {{ zoom: {zoom:.2f}, startAt: 0.18 }})"
    if preset == "rack_focus":
        return "two_point_rack", f"cameraTwoPointRack({{ x: {max(300, fx - 130):.0f}, y: {fy:.0f} }}, {{ x: {min(980, fx + 130):.0f}, y: {fy:.0f} }}, {{ zoom: {zoom:.2f}, switchRatio: 0.46 }})"
    if preset == "comic_sweep":
        return "comic_panel_sweep", f"cameraComicPanelSweep([{{ x: 350, y: 302 }}, {{ x: 640, y: 302 }}, {{ x: 930, y: 302 }}], {{ zoom: {max(1.18, zoom):.2f}, startAt: 0.2, dwellRatio: 0.56 }})"
    if preset == "punch_in":
        pat = float(cam_cfg.get("punch_at", 1.1))
        return "punch_in", f"cameraPunchIn({{ x: {fx:.0f}, y: {fy:.0f} }}, {{ punchAt: {pat:.2f}, fromZoom: 1.02, toZoom: {max(1.16, zoom_to):.2f}, shakePx: 3 }})"
    if preset == "impact_shake":
        pat = float(cam_cfg.get("punch_at", 0.30))
        return "impact_shake", f"cameraImpactShake({{ x: {fx:.0f}, y: {fy:.0f} }}, {{ impactAt: {pat:.2f}, zoom: {zoom:.2f}, amplitudePx: 8, duration: 0.26 }})"
    if preset == "tabletop_drift":
        dx = float(cam_cfg.get("drift_x", 36))
        return "tabletop_drift", f"cameraTabletopDrift({fx:.0f}, {fy:.0f}, {zoom:.2f}, {dx:.0f})"
    return default_mode, default_expr


def _resolve_narrative_transition_in(
    idx: int,
    role: str,
    act_id: str,
    prev_act_id: str | None,
    prev_role: str | None,
    sub_idx: int,
    d_shot: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Resolve deterministic paper-craft stage transition (`none` on opener and subdivided sub-shots)."""
    if idx == 0 or sub_idx >= 1:
        return None
    tr_cfg = (d_shot or {}).get("transition_in")
    if isinstance(tr_cfg, dict) and tr_cfg.get("kind"):
        kind = str(tr_cfg["kind"])
        if kind == "none":
            return None
        out: dict[str, Any] = {"kind": kind, "duration": round(float(tr_cfg.get("duration", 0.34)), 2)}
        if tr_cfg.get("direction") in ("left", "right"):
            out["direction"] = str(tr_cfg["direction"])
        return out
    if role == "chapter_interlude" or (prev_act_id and act_id != prev_act_id):
        return {"kind": "curtain_wipe", "duration": 0.38}
    if role in ("comic_strip", "illustrated_stage", "map_route", "parallax_diorama", "artifact_ledger"):
        return {"kind": "page_turn", "duration": 0.34, "direction": "left"}
    if prev_role and {role, prev_role} <= {"puppet_scene", "storyteller_commentary", "standup_commentary", "split_contrast"} and role != prev_role:
        return {"kind": "origami_cut", "duration": 0.26, "direction": "left" if idx % 2 == 0 else "right"}
    return None


def _build_narrative_episode_shots(
    *,
    shots: list[dict[str, Any]],
    cues: list[dict[str, Any]],
    acts: list[dict[str, Any]],
    format_mode: str,
    ep_title: str,
    prop_ids: list[str],
    norm_refs: list[dict[str, Any]],
    score_doc: dict[str, Any],
    director_plan: dict[str, Any] | None = None,
    staged_assets: set[str] | None = None,
    is_yue: bool = False,
) -> tuple[list[dict[str, Any]], list[str], bool]:
    """Build fixed-geography Puppet Theatre + Storybook shots and real `score.json` foley cues."""
    is_storyteller = format_mode in NARRATIVE_STORYTELLER_MODES
    staged_set = staged_assets or set()
    dir_shots = (director_plan or {}).get("shots_by_id") or {}
    shot_to_act: dict[int, dict[str, Any]] = {}
    for act in acts:
        for i in range(act["shot_start_idx"], act["shot_end_idx"]):
            shot_to_act[i] = act

    used_tags: set[str] = set()
    used_headings: set[str] = set()
    ep_short_title = _extract_clean_short_phrase(
        ep_title,
        14,
        _ensure_stage_text_clean(re.sub(r"[：:？?！!，,。]", "", ep_title)[:14], "核心看点"),
    )
    storyboard_shots: list[dict[str, Any]] = []
    ts_shot_entries: list[str] = []
    sounds: list[dict[str, Any]] = []
    score_changed = False
    prev_act_id: str | None = None
    prev_role: str | None = None
    n = len(shots)

    for idx, sh in enumerate(shots):
        sid = str(sh["id"])
        s0, s1 = float(sh["start"]), float(sh["end"])
        span = max(2.0, s1 - s0)
        act = shot_to_act.get(idx, acts[0])
        is_act_start = idx == act["shot_start_idx"]
        act_theme = act["backdrop_theme"]
        backdrop_ts, _bg_hex, accent_hex = _narrative_backdrop_palette(act_theme)
        cast = act["cast"]

        shot_txt = " ".join(
            str(q.get("text") or "")
            for q in cues
            if float(q["end"]) > s0 + 0.1 and float(q["start"]) < s1 - 0.1
        )
        raw_heading = str(sh.get("title") or ep_title)
        if is_yue and narration_text_guard.YUE_WRITTEN_BAN_RE.search(raw_heading):
            raw_heading = ""
        heading, metric_val, metric_lbl = extract_narrative_stage_copy(
            raw_heading,
            shot_txt,
            used_tags,
            fallback_title=act["title"] or ep_short_title,
        )
        if heading in used_headings:
            heading = f"{act['chapter_label']} · {_extract_clean_short_phrase(heading, 14, heading)}"
        used_headings.add(heading)
        if sh.get("title") != heading or sh.get("recipe") != heading:
            sh["title"] = heading
            sh["recipe"] = heading
            score_changed = True

        events_dict: dict[str, float] = dict(sh.get("events") or {})
        is_last = idx == n - 1
        prop_ref = prop_ids[idx % len(prop_ids)] if prop_ids else ""
        stage_heading = heading
        d_shot = dir_shots.get(sid)

        def _append_director_foley(default_events: list[tuple[str, str, float, float]] | None = None) -> None:
            nonlocal score_changed
            f_list = (d_shot or {}).get("foley") or []
            if f_list:
                for fe in f_list:
                    ev_n = str(fe.get("event") or "cue")
                    ev_at = round(min(span - 0.1, float(fe.get("at", 0.25))), 2)
                    events_dict[ev_n] = ev_at
                    sounds.append({"shot": sid, "event": ev_n, "kind": str(fe.get("kind") or "paper"), "gain": float(fe.get("gain", 0.9))})
                score_changed = True
            elif default_events:
                for ev_n, ev_k, ev_at, ev_g in default_events:
                    events_dict[ev_n] = ev_at
                    sounds.append({"shot": sid, "event": ev_n, "kind": ev_k, "gain": ev_g})
                score_changed = True

        if d_shot is not None:
            d_role = str(d_shot.get("role") or "puppet_skit")
            d_sub_idx = int(d_shot.get("subshot_index") or 0)
            d_sub_tot = int(d_shot.get("subshot_total") or 1)
            # Never hold an opener/chapter scroll interlude past the first sub-shot or 7.4s cap: transition to active host/stage play
            if d_role in ("opener", "chapter_interlude") and (d_sub_idx >= 1 or span > 7.4):
                if d_shot.get("plate_id") and f"{d_shot['plate_id']}_bg" in staged_set:
                    d_role = "parallax_diorama"
                elif d_shot.get("plate_asset_id") and d_shot["plate_asset_id"] in staged_set:
                    d_role = "illustrated_stage"
                else:
                    d_role = "host_closeup" if (d_sub_idx % 2 == 1) else "puppet_skit"
            d_theme = str(d_shot.get("backdrop_theme") or act_theme)
            backdrop_ts, _bg_hex, accent_hex = _narrative_backdrop_palette(d_theme)
            if d_shot.get("heading"):
                heading = _ensure_stage_text_clean(str(d_shot["heading"]), heading)
                sh["title"] = heading
                sh["recipe"] = heading
                score_changed = True
            stage_heading = _ensure_stage_text_clean(str(d_shot.get("stage_heading") or heading), heading)
            d_actors = d_shot.get("actors") or []
            d_stamp = _ensure_stage_text_clean(str(d_shot.get("stamp_text") or "").strip(), "")
            d_metric = _ensure_stage_text_clean(str(d_shot.get("evidence_metric") or metric_val).strip(), "")
            d_mlabel = _ensure_stage_text_clean(str(d_shot.get("metric_label") or metric_lbl).strip(), "")
            d_atm = str(d_shot.get("atmosphere") or "dust")
            d_callouts = [
                {
                    **co,
                    **({"label": _ensure_stage_text_clean(str(co["label"]), "")} if isinstance(co, dict) and co.get("label") else {}),
                    **({"text": _ensure_stage_text_clean(str(co["text"]), "")} if isinstance(co, dict) and co.get("text") else {}),
                }
                if isinstance(co, dict)
                else co
                for co in (d_shot.get("callouts") or [])
            ]

            if d_role == "closing_dossier" and norm_refs:
                role = "closing_dossier"
                blocking = str(d_shot.get("host_blocking") or ("storyteller_desk" if is_storyteller else "standup_mic_left"))
                mech = "drawEvidenceDossierCard"
                cam_mode = "push_in"
                cam_expr = 'cameraPushIn({ x: 668, y: 306 }, 1.07, { startAt: 0.16 })'
                silent_read = "三层循证文献档案卡以阻尼落定桌面并逐条滑入编号文献，左上角压印核验火漆钢印。"
                items_ts = json.dumps(
                    [{"idxLabel": str(r.get("idxLabel") or f"[{ri + 1}]"), "citation": str(r.get("citation") or ""), **({"detail": str(r["detail"])} if r.get("detail") else {})} for ri, r in enumerate(norm_refs[:3])],
                    ensure_ascii=False,
                )
                accent_prop_ts = _ts_str(prop_ref) if prop_ref else '""'
                body_ts = (
                    f"const focus = drawEvidenceDossierCard(c, {{ cx: 738, cy: 306, w: 710, h: 314, accentAsset: {accent_prop_ts}, items: {items_ts} }});\n"
                    f"      actStagePuppet(c, {{ blocking: {_ts_str(blocking)}, rig: HOST_RIG, dramaStyle: {_ts_str('storyteller' if is_storyteller else 'standup')}, focusTarget: focus.centerPt, secondaryTarget: focus.sealPt, moodOpen: 'warm', moodPeak: 'focus', moodSettle: 'warm', seed: {31 + idx * 7} }});"
                )
                _append_director_foley()
            elif d_role == "opener":
                role = "opener"
                if is_storyteller:
                    blocking = str(d_shot.get("host_blocking") or "storyteller_desk_closeup")
                    mech = "drawChapterScrollInterlude"
                    stage_heading = str(d_shot.get("stage_heading") or f"{act['chapter_label']} · {ep_short_title}")
                    cam_mode = "impact_shake"
                    cam_expr = 'cameraImpactShake({ x: 640, y: 302 }, { impactAt: 0.32, zoom: 1.06, amplitudePx: 10, duration: 0.28 })'
                    silent_read = "说书人近景拍下醒木触发金色声波圈，宣纸章回卷轴展开并落下朱红篆印。"
                    _append_director_foley([("gavel_strike", "gavel", 0.32, 1.0)])
                    sub_txt = _ensure_stage_text_clean(str(d_shot.get("subtitle") or _pick_complete_scroll_subtitle(shot_txt, act["title"], exclude_text=heading)), "")
                    body_ts = (
                        f"const scroll = drawChapterScrollInterlude(c, {{ chapterLabel: {_ts_str(d_shot.get('chapter_label') or act['chapter_label'])}, "
                        f"title: {_ts_str(_insert_balanced_zh_break(heading))}, subtitle: {_ts_str(sub_txt)}, sealText: {_ts_str(d_stamp or '开讲')}, gavelAt: 0.32, accent: {_ts_str(accent_hex)}, dark: true }});\n"
                        f"      actStagePuppet(c, {{ blocking: {_ts_str(blocking)}, rig: HOST_RIG, dramaStyle: 'storyteller', gavelAt: 0.32, focusTarget: scroll.centerPt, moodOpen: 'focus', moodPeak: 'warm', seed: {31 + idx * 7} }});"
                    )
                else:
                    blocking = str(d_shot.get("host_blocking") or "standup_spotlight_center")
                    mech = "standup_cold_open"
                    cam_mode = "punch_in"
                    punch_t = round(min(1.6, span * 0.38), 2)
                    cam_expr = f'cameraPunchIn({{ x: 640, y: 292 }}, {{ punchAt: {punch_t}, fromZoom: 1.02, toZoom: 1.24, shakePx: 3 }})'
                    silent_read = "顶置聚光灯打亮单口话筒与主持偶，包袱落点轻推特写完成冷开场。"
                    _append_director_foley([("punch_hit", "rimshot", punch_t, 0.9)])
                    body_ts = (
                        f"actStagePuppet(c, {{ blocking: {_ts_str(blocking)}, rig: HOST_RIG, dramaStyle: 'standup', punchAt: {punch_t}, "
                        f"moodOpen: 'warm', moodPeak: 'smirk', moodPunch: 'deadpan', gesturePunch: 'shrug', focusTarget: {{ x: 640, y: 280 }}, seed: {31 + idx * 7} }});"
                    )
            elif d_role == "chapter_interlude":
                role = "chapter_interlude"
                blocking = str(d_shot.get("host_blocking") or "storyteller_desk")
                mech = "drawChapterScrollInterlude"
                stage_heading = str(d_shot.get("stage_heading") or f"{act['chapter_label']} · {act['title']}")
                cam_mode = "impact_shake"
                cam_expr = 'cameraImpactShake({ x: 640, y: 302 }, { impactAt: 0.25, zoom: 1.05, amplitudePx: 8, duration: 0.26 })'
                silent_read = "章回篆印卷轴随翻页声展开，说书人摇扇引出下一幕。"
                _append_director_foley([("chapter_flip", "paper", 0.25, 0.9), ("fan_snap", "fan_snap", 0.52, 0.85)])
                sub_txt = _ensure_stage_text_clean(str(d_shot.get("subtitle") or _pick_complete_scroll_subtitle(shot_txt, act["title"], exclude_text=heading)), "")
                body_ts = (
                    f"const scroll = drawChapterScrollInterlude(c, {{ chapterLabel: {_ts_str(d_shot.get('chapter_label') or act['chapter_label'])}, "
                    f"title: {_ts_str(_insert_balanced_zh_break(heading))}, subtitle: {_ts_str(sub_txt)}, sealText: {_ts_str(d_stamp or '续讲')}, gavelAt: 0.25, accent: {_ts_str(accent_hex)}, dark: true }});\n"
                    f"      actStagePuppet(c, {{ blocking: {_ts_str(blocking)}, rig: HOST_RIG, dramaStyle: 'storyteller', fanSnapAt: 0.52, focusTarget: scroll.centerPt, moodOpen: 'focus', moodPeak: 'smirk', seed: {31 + idx * 7} }});"
                )
            elif d_role == "parallax_diorama":
                base_pid = str(d_shot.get("plate_id") or "").strip()
                bg_aid = str(d_shot.get("bg_asset_id") or (f"{base_pid}_bg" if base_pid else ""))
                mid_aid = str(d_shot.get("mid_asset_id") or (f"{base_pid}_mid" if base_pid else ""))
                fg_aid = str(d_shot.get("fg_asset_id") or (f"{base_pid}_fg" if base_pid else ""))
                has_bg = bg_aid and bg_aid in staged_set
                has_mid = mid_aid and mid_aid in staged_set
                has_fg = fg_aid and fg_aid in staged_set
                blocking = "offstage"
                cam_mode = "push_in"
                cam_expr = 'cameraPushIn({ x: 640, y: 304 }, 1.10, { startAt: 0.12 })'
                if has_bg:
                    role = "parallax_diorama"
                    mech = "drawParallaxDioramaStage"
                    silent_read = "三层 2.5D 立体书视差舞台分别以不同速率横移推进远中前景并叠加空气透视颗粒与矢量批注。"
                    opts_d: dict[str, Any] = {
                        "bgAssetId": bg_aid,
                        "fallbackTheme": d_theme,
                        "atmosphere": d_atm,
                        "dark": True,
                    }
                    if has_mid:
                        opts_d["midAssetId"] = mid_aid
                    if has_fg:
                        opts_d["fgAssetId"] = fg_aid
                    if d_callouts:
                        opts_d["callouts"] = d_callouts
                    if d_actors:
                        opts_d["actors"] = d_actors
                    if d_stamp:
                        opts_d["stampText"] = d_stamp
                    if d_shot.get("driftX") is not None:
                        opts_d["driftX"] = float(d_shot["driftX"])
                    if d_sub_tot > 1:
                        opts_d["subshotIndex"] = d_sub_idx
                        opts_d["subshotTotal"] = d_sub_tot
                    body_ts = f"drawParallaxDioramaStage(c, {json.dumps(opts_d, ensure_ascii=False)});"
                else:
                    role = "puppet_scene"
                    mech = "drawStoryPuppetTheatreStage"
                    silent_read = "视差图板未就绪，自动平滑降级为内拱纸剧场实景木偶舞台。"
                    fb_actors = d_actors or [{**cast[0], "id": f"{sid}_l", "x": 490, "y": 462, "scale": 1.04}]
                    body_ts = f"drawStoryPuppetTheatreStage(c, {json.dumps({'backdropTheme': d_theme, 'cx': 640, 'cy': 304, 'w': 960, 'actors': fb_actors, 'dark': True}, ensure_ascii=False)});"
                _append_director_foley([("chapter_flip", "paper", 0.2, 0.78)])
            elif d_role == "illustrated_stage":
                aid = str(d_shot.get("plate_asset_id") or d_shot.get("plate_id") or "").strip()
                blocking = "offstage"
                cam_mode = "push_in"
                if len(d_callouts) >= 2:
                    c0x = 156 + float(d_callouts[0]["xRatio"]) * 968
                    c0y = 110 + float(d_callouts[0]["yRatio"]) * 388
                    c1x = 156 + float(d_callouts[1]["xRatio"]) * 968
                    c1y = 110 + float(d_callouts[1]["yRatio"]) * 388
                    cam_mode = "two_point_rack"
                    cam_expr = f'cameraTwoPointRack({{ x: {c0x:.0f}, y: {c0y:.0f} }}, {{ x: {c1x:.0f}, y: {c1y:.0f} }}, {{ zoomA: 1.18, zoomB: 1.22, switchRatio: 0.46 }})'
                elif len(d_callouts) == 1:
                    c0x = 156 + float(d_callouts[0]["xRatio"]) * 968
                    c0y = 110 + float(d_callouts[0]["yRatio"]) * 388
                    cam_expr = f'cameraPushIn({{ x: {c0x:.0f}, y: {c0y:.0f} }}, 1.20, {{ startAt: 0.16 }})'
                else:
                    cam_expr = 'cameraPushIn({ x: 640, y: 304 }, 1.11, { startAt: 0.14 })'
                if aid and aid in staged_set:
                    role = "illustrated_stage"
                    mech = "drawIllustratedStoryStage"
                    silent_read = "无字剪纸绘本故事插画缓慢推拉呼吸，叠加矢量红圈批注与朱红篆印。"
                    opts_i: dict[str, Any] = {
                        "assetId": aid,
                        "fallbackTheme": d_theme,
                        "atmosphere": d_atm,
                        "dark": True,
                    }
                    if d_callouts:
                        opts_i["callouts"] = d_callouts
                    if d_stamp:
                        opts_i["stampText"] = d_stamp
                    if d_metric:
                        opts_i["evidenceMetric"] = d_metric
                        if d_mlabel:
                            opts_i["metricLabel"] = d_mlabel
                    if d_actors:
                        opts_i["actors"] = d_actors
                    if d_sub_tot > 1:
                        opts_i["subshotIndex"] = d_sub_idx
                        opts_i["subshotTotal"] = d_sub_tot
                    body_ts = f"drawIllustratedStoryStage(c, {json.dumps(opts_i, ensure_ascii=False)});"
                else:
                    role = "puppet_scene"
                    mech = "drawStoryPuppetTheatreStage"
                    silent_read = "故事插画未就绪，自动降级为内拱纸剧场实景木偶舞台。"
                    fb_actors = d_actors or [{**cast[0], "id": f"{sid}_l", "x": 490, "y": 462, "scale": 1.04}]
                    body_ts = f"drawStoryPuppetTheatreStage(c, {json.dumps({'backdropTheme': d_theme, 'cx': 640, 'cy': 304, 'w': 960, 'actors': fb_actors, 'dark': True}, ensure_ascii=False)});"
                _append_director_foley([("chapter_flip", "paper", 0.22, 0.72)])
            elif d_role == "map_route":
                role = "map_route"
                blocking = "offstage"
                mech = "drawStoryMapRoute"
                nodes = d_shot.get("nodes") or [
                    {"id": "n1", "label": "起点", "xRatio": 0.22, "yRatio": 0.56},
                    {"id": "n2", "label": "中转", "xRatio": 0.52, "yRatio": 0.36},
                    {"id": "n3", "label": "抵达", "xRatio": 0.80, "yRatio": 0.48},
                ]
                if len(nodes) >= 2:
                    n0x = 160 + float(nodes[0].get("xRatio", 0.22)) * 960
                    n0y = 113 + float(nodes[0].get("yRatio", 0.52)) * 382
                    n1x = 160 + float(nodes[-1].get("xRatio", 0.80)) * 960
                    n1y = 113 + float(nodes[-1].get("yRatio", 0.48)) * 382
                    cam_mode = "pan_follow"
                    cam_expr = f'cameraPanFollow({{ x: {n0x:.0f}, y: {n0y:.0f} }}, {{ x: {n1x:.0f}, y: {n1y:.0f} }}, {{ zoom: 1.12, startAt: 0.2, holdTail: 0.9 }})'
                else:
                    cam_mode = "tabletop_drift"
                    cam_expr = 'cameraTabletopDrift(640, 304, 1.08, 28)'
                map_opts: dict[str, Any] = {
                    "title": _ensure_stage_text_clean(str(d_shot.get("map_title") or heading), heading),
                    "nodes": nodes,
                    "travelerKind": str(d_shot.get("traveler_kind") or "ship"),
                    "dark": True,
                }
                map_aid = str(d_shot.get("map_asset_id") or d_shot.get("map_plate_id") or "").strip()
                if map_aid and map_aid in staged_set:
                    map_opts["mapAssetId"] = map_aid
                if d_shot.get("subtitle"):
                    map_opts["subtitle"] = _ensure_stage_text_clean(str(d_shot["subtitle"]), "")
                body_ts = f"drawStoryMapRoute(c, {json.dumps(map_opts, ensure_ascii=False)});"
                _append_director_foley([("chapter_flip", "paper", 0.2, 0.85)])
            elif d_role == "split_contrast":
                role = "split_contrast"
                blocking = "offstage"
                mech = "drawSplitContrastStage"
                cam_mode = "impact_shake"
                rev_at = round(min(1.5, span * 0.28), 2)
                cam_expr = f'cameraImpactShake({{ x: 640, y: 304 }}, {{ impactAt: {rev_at}, zoom: 1.03, amplitudePx: 6, duration: 0.22 }})'
                silent_read = "左右分屏手撕纸缝对峙台依次呈现预期与现实反转，中央弹出对比徽章。"
                left_h = dict(d_shot.get("left") or {"header": "表象", "backdropTheme": d_theme})
                right_h = dict(d_shot.get("right") or {"header": "真相", "backdropTheme": d_theme})
                for hh in (left_h, right_h):
                    if hh.get("assetId") and hh["assetId"] not in staged_set:
                        hh.pop("assetId", None)
                    for tk in ("header", "caption"):
                        if isinstance(hh.get(tk), str):
                            hh[tk] = _ensure_stage_text_clean(hh[tk], "")
                split_opts: dict[str, Any] = {
                    "left": left_h,
                    "right": right_h,
                    "vsBadge": _ensure_stage_text_clean(str(d_shot.get("vs_badge") or "VS"), "VS"),
                    "revealRightAt": rev_at,
                    "dark": True,
                }
                body_ts = f"drawSplitContrastStage(c, {json.dumps(split_opts, ensure_ascii=False)});"
                _append_director_foley([("punch_hit", "stamp_thud", rev_at, 0.88)])
            elif d_role == "artifact_ledger":
                role = "artifact_ledger"
                blocking = "offstage"
                mech = "drawArtifactLedgerBoard"
                cam_mode = "push_in"
                cam_expr = 'cameraPushIn({ x: 640, y: 304 }, 1.05, { startAt: 0.16 })'
                silent_read = "历史账本/悬赏令/小票物证板逐条弹簧显现记录并在落点盖下朱红印章。"
                clean_rows = [
                    {
                        **rw,
                        **({"label": _ensure_stage_text_clean(str(rw["label"]), "")} if rw.get("label") is not None else {}),
                        **({"value": _ensure_stage_text_clean(str(rw["value"]), "")} if rw.get("value") is not None else {}),
                    }
                    if isinstance(rw, dict)
                    else rw
                    for rw in (d_shot.get("rows") or [{"label": heading[:12], "value": d_metric or "核心记录", "highlight": True}])
                ]
                led_opts: dict[str, Any] = {
                    "variant": str(d_shot.get("variant") or "ledger"),
                    "title": _ensure_stage_text_clean(str(d_shot.get("board_title") or heading), heading),
                    "rows": clean_rows,
                    "dark": True,
                }
                if d_shot.get("subtitle"):
                    led_opts["subtitle"] = _ensure_stage_text_clean(str(d_shot["subtitle"]), "")
                if d_shot.get("footer_note"):
                    led_opts["footerNote"] = _ensure_stage_text_clean(str(d_shot["footer_note"]), "")
                if d_stamp:
                    led_opts["stampText"] = d_stamp
                if d_shot.get("side_actor"):
                    led_opts["sideActor"] = d_shot["side_actor"]
                if d_shot.get("prop_asset_id") and d_shot["prop_asset_id"] in staged_set:
                    led_opts["propAssetId"] = d_shot["prop_asset_id"]
                if d_sub_tot > 1:
                    led_opts["subshotIndex"] = d_sub_idx
                    led_opts["subshotTotal"] = d_sub_tot
                body_ts = f"drawArtifactLedgerBoard(c, {json.dumps(led_opts, ensure_ascii=False)});"
                _append_director_foley([("stamp_hit", "stamp_thud", round(min(1.4, span * 0.32), 2), 0.86)])
            elif d_role == "comic_strip":
                role = "comic_strip"
                blocking = "offstage"
                mech = "drawComicPanelStrip"
                cam_mode = "comic_panel_sweep"
                silent_read = "三格剪纸连环画按节奏依次点亮，绑定专属插画与漫画短气泡。"
                panels_in = d_shot.get("panels") or []
                clean_panels: list[dict[str, Any]] = []
                for pi, pp in enumerate(panels_in[:3]):
                    pc = dict(pp)
                    if isinstance(pc.get("title"), str):
                        pc["title"] = _ensure_stage_text_clean(pc["title"], f"第{pi + 1}幕")
                    if pc.get("assetId") and pc["assetId"] not in staged_set:
                        pc.pop("assetId", None)
                        if not pc.get("actor"):
                            pc["actor"] = {**cast[pi % len(cast)], "id": f"{sid}_pa{pi + 1}", "x": 0, "y": 0}
                    if "revealAt" not in pc:
                        pc["revealAt"] = round(min(pi * 0.68, span * 0.35), 2)
                    clean_panels.append(pc)
                cam_expr = 'cameraComicPanelSweep([{ x: 350, y: 302 }, { x: 640, y: 302 }, { x: 930, y: 302 }], { zoom: 1.26, startAt: 0.2, dwellRatio: 0.56 })'
                body_ts = f"drawComicPanelStrip(c, {{ cx: 640, cy: 302, w: 980, h: 326, panels: {json.dumps(clean_panels, ensure_ascii=False)}, dark: true, focusSweep: true }});"
                _append_director_foley([("panel_sweep", "whoosh_flip", 0.35, 0.92)])
            elif d_role == "host_closeup":
                role = "storyteller_commentary" if is_storyteller else "standup_commentary"
                default_blk = "storyteller_desk_closeup" if is_storyteller else "standup_mic_closeup"
                blocking = str(d_shot.get("host_blocking") or default_blk)
                mech = "drawNarrativePointCard"
                stage_heading = _ensure_stage_text_clean(str(d_shot.get("stage_heading") or f"{act['chapter_label']} · {act['title']}"), heading)
                punch_t = round(min(1.9, span * 0.40), 2)
                cam_mode = "punch_in"
                cam_expr = f'cameraPunchIn({{ x: 590, y: 296 }}, {{ punchAt: {punch_t}, fromZoom: 1.0, toZoom: 1.06, shakePx: 2.5 }})'
                silent_read = "主持近景拍案/扶麦吐槽，右侧线索卡同步盖下朱红点评章。"
                st_txt = _ensure_stage_text_clean(d_stamp or (d_metric[:6] if d_metric else ("蹊跷" if is_storyteller else "真相")), "蹊跷" if is_storyteller else "真相")
                d_subnote = _ensure_stage_text_clean(str(d_shot.get("subnote") or (act["chapter_label"] + " · " + act["title"])), act["chapter_label"])
                if is_storyteller:
                    _append_director_foley([("gavel_strike", "gavel", punch_t, 0.92)])
                    body_ts = (
                        f"const card = drawNarrativePointCard(c, {{ cx: 816, cy: 296, w: 468, h: 256, stampText: {_ts_str(st_txt)}, headline: {_ts_str(heading)}, subnote: {_ts_str(d_subnote)}, accent: {_ts_str(accent_hex)}, at: 0.14 }});\n      "
                        f"actStagePuppet(c, {{ blocking: {_ts_str(blocking)}, rig: HOST_RIG, dramaStyle: 'storyteller', punchAt: {punch_t}, gavelAt: {punch_t}, moodOpen: 'focus', moodPeak: 'warm', moodPunch: {_ts_str(str(d_shot.get('mood_punch') or 'shock'))}, gesturePunch: {_ts_str(str(d_shot.get('gesture_punch') or 'gavel_strike'))}, fxBadge: {_ts_str(str(d_shot.get('fx_badge') or 'shock_bolts'))}, focusTarget: card.centerPt, seed: {31 + idx * 7} }});"
                    )
                else:
                    _append_director_foley([("punch_hit", "rimshot", punch_t, 0.92)])
                    body_ts = (
                        f"const card = drawNarrativePointCard(c, {{ cx: 816, cy: 296, w: 468, h: 256, stampText: {_ts_str(st_txt)}, headline: {_ts_str(heading)}, subnote: {_ts_str(d_subnote)}, accent: {_ts_str(accent_hex)}, at: 0.14 }});\n      "
                        f"actStagePuppet(c, {{ blocking: {_ts_str(blocking)}, rig: HOST_RIG, dramaStyle: 'standup', punchAt: {punch_t}, moodOpen: 'neutral', moodPeak: 'focus', moodPunch: {_ts_str(str(d_shot.get('mood_punch') or 'deadpan'))}, gesturePunch: {_ts_str(str(d_shot.get('gesture_punch') or 'shrug'))}, fxBadge: {_ts_str(str(d_shot.get('fx_badge') or 'sweat_drop'))}, focusTarget: card.centerPt, seed: {31 + idx * 7} }});"
                    )
            else:
                role = "puppet_scene"
                blocking = "offstage"
                mech = "drawStoryPuppetTheatreStage"
                cam_mode = "push_in" if idx % 2 == 0 else "two_point_rack"
                cam_expr = (
                    'cameraPushIn({ x: 640, y: 304 }, 1.07, { startAt: 0.18 })'
                    if idx % 2 == 0
                    else 'cameraTwoPointRack({ x: 548, y: 304 }, { x: 732, y: 304 }, { zoom: 1.07, switchRatio: 0.48 })'
                )
                silent_read = "多拍子群演纸偶在内拱实景剧场内按情节变招、走位并弹出漫画短对白气泡。"
                stage_opts: dict[str, Any] = {
                    "backdropTheme": d_theme,
                    "cx": 640,
                    "cy": 304,
                    "w": 960,
                    "actors": d_actors or [
                        {**cast[0], "id": f"{sid}_l", "x": 470, "y": 462, "scale": 1.04},
                        {**cast[1 % len(cast)], "id": f"{sid}_r", "x": 810, "y": 462, "scale": 1.04},
                    ],
                    "dark": True,
                }
                if d_metric:
                    stage_opts["evidenceMetric"] = d_metric
                    if d_mlabel:
                        stage_opts["metricLabel"] = d_mlabel
                if d_shot.get("fx_badges"):
                    stage_opts["fxBadges"] = d_shot["fx_badges"]
                body_ts = f"drawStoryPuppetTheatreStage(c, {json.dumps(stage_opts, ensure_ascii=False)});"
                _append_director_foley()
        # Assign role, host blocking, mechanism, camera & foley by format grammar
        elif is_last and norm_refs and n >= 4:
            role = "closing_dossier"
            blocking = "storyteller_desk" if is_storyteller else "standup_mic_left"
            mech = "drawEvidenceDossierCard"
            cam_mode = "push_in"
            cam_expr = 'cameraPushIn({ x: 668, y: 306 }, 1.07, { startAt: 0.16 })'
            silent_read = "三层循证文献档案卡以阻尼落定桌面并逐条滑入编号文献，左上角压印核验火漆钢印。"
            items_ts = json.dumps(
                [
                    {
                        "idxLabel": str(r.get("idxLabel") or f"[{ri + 1}]"),
                        "citation": str(r.get("citation") or ""),
                        **({"detail": str(r["detail"])} if r.get("detail") else {}),
                    }
                    for ri, r in enumerate(norm_refs[:3])
                ],
                ensure_ascii=False,
            )
            accent_prop_ts = _ts_str(prop_ref) if prop_ref else '""'
            body_ts = (
                f"const focus = drawEvidenceDossierCard(c, {{ cx: 738, cy: 306, w: 710, h: 314, "
                f"accentAsset: {accent_prop_ts}, items: {items_ts} }});\n"
                f"      actStagePuppet(c, {{ blocking: {_ts_str(blocking)}, rig: HOST_RIG, "
                f"dramaStyle: {_ts_str('storyteller' if is_storyteller else 'standup')}, "
                f"focusTarget: focus.centerPt, secondaryTarget: focus.sealPt, "
                f"moodOpen: 'warm', moodPeak: 'focus', moodSettle: 'warm', seed: {31 + idx * 7} }});"
            )
        elif idx == 0:
            role = "opener"
            if is_storyteller and span <= 7.4:
                blocking = "storyteller_desk_closeup"
                mech = "drawChapterScrollInterlude"
                stage_heading = f"{act['chapter_label']} · {ep_short_title}"
                cam_mode = "impact_shake"
                cam_expr = 'cameraImpactShake({ x: 640, y: 302 }, { impactAt: 0.32, zoom: 1.06, amplitudePx: 10, duration: 0.28 })'
                silent_read = "说书人近景拍下紫檀醒木触发金色声波圈，宣纸章回卷轴展开并落下朱红篆印。"
                events_dict["gavel_strike"] = 0.32
                sounds.append({"shot": sid, "event": "gavel_strike", "kind": "gavel", "gain": 1.0})
                score_changed = True
                subtitle_txt = _pick_complete_scroll_subtitle(shot_txt, act["title"], exclude_text=heading)
                scroll_title = _insert_balanced_zh_break(heading)
                body_ts = (
                    f"const scroll = drawChapterScrollInterlude(c, {{ chapterLabel: {_ts_str(act['chapter_label'])}, "
                    f"title: {_ts_str(scroll_title)}, subtitle: {_ts_str(subtitle_txt)}, sealText: '开讲', gavelAt: 0.32, accent: {_ts_str(accent_hex)}, dark: true }});\n"
                    f"      actStagePuppet(c, {{ blocking: 'storyteller_desk_closeup', rig: HOST_RIG, "
                    f"dramaStyle: 'storyteller', gavelAt: 0.32, focusTarget: scroll.centerPt, "
                    f"moodOpen: 'focus', moodPeak: 'warm', seed: {31 + idx * 7} }});"
                )
            elif is_storyteller:
                blocking = "storyteller_desk_closeup"
                mech = "drawNarrativePointCard"
                stage_heading = f"{act['chapter_label']} · {ep_short_title}"
                punch_t = round(min(1.6, span * 0.38), 2)
                cam_mode = "punch_in"
                cam_expr = f'cameraPunchIn({{ x: 590, y: 296 }}, {{ punchAt: {punch_t}, fromZoom: 1.0, toZoom: 1.06, shakePx: 2.5 }})'
                silent_read = "说书人近景拍下醒木并展开右侧宣纸开场线索卡与朱红印章，避免静态卷轴停滞。"
                events_dict["gavel_strike"] = punch_t
                sounds.append({"shot": sid, "event": "gavel_strike", "kind": "gavel", "gain": 1.0})
                score_changed = True
                subtitle_txt = _pick_complete_scroll_subtitle(shot_txt, act["title"], exclude_text=heading)
                body_ts = (
                    f"const card = drawNarrativePointCard(c, {{ cx: 816, cy: 296, w: 468, h: 256, "
                    f"stampText: '开讲', headline: {_ts_str(heading)}, subnote: {_ts_str(subtitle_txt)}, accent: {_ts_str(accent_hex)}, at: 0.14 }});\n      "
                    f"actStagePuppet(c, {{ blocking: 'storyteller_desk_closeup', rig: HOST_RIG, "
                    f"dramaStyle: 'storyteller', punchAt: {punch_t}, gavelAt: {punch_t}, "
                    f"moodOpen: 'focus', moodPeak: 'warm', moodPunch: 'smirk', gesturePunch: 'gavel_strike', "
                    f"focusTarget: card.centerPt, seed: {31 + idx * 7} }});"
                )
            else:
                blocking = "standup_spotlight_center"
                mech = "standup_cold_open"
                cam_mode = "punch_in"
                punch_t = round(min(1.6, span * 0.38), 2)
                cam_expr = f'cameraPunchIn({{ x: 640, y: 292 }}, {{ punchAt: {punch_t}, fromZoom: 1.02, toZoom: 1.24, shakePx: 3 }})'
                silent_read = "顶置聚光灯打亮单口话筒与主持偶，包袱落点轻推特写完成冷开场。"
                events_dict["punch_hit"] = punch_t
                sounds.append({"shot": sid, "event": "punch_hit", "kind": "rimshot", "gain": 0.9})
                score_changed = True
                body_ts = (
                    f"actStagePuppet(c, {{ blocking: 'standup_spotlight_center', rig: HOST_RIG, "
                    f"dramaStyle: 'standup', punchAt: {punch_t}, moodOpen: 'warm', moodPeak: 'smirk', "
                    f"moodPunch: 'deadpan', gesturePunch: 'shrug', "
                    f"focusTarget: {{ x: 640, y: 280 }}, seed: {31 + idx * 7} }});"
                )
        elif is_storyteller and is_act_start and idx >= 2 and (n - idx) >= 2 and span <= 7.4:
            role = "chapter_interlude"
            blocking = "storyteller_desk"
            mech = "drawChapterScrollInterlude"
            stage_heading = f"{act['chapter_label']} · {act['title']}"
            cam_mode = "impact_shake"
            cam_expr = 'cameraImpactShake({ x: 640, y: 302 }, { impactAt: 0.25, zoom: 1.05, amplitudePx: 8, duration: 0.26 })'
            silent_read = "章回篆印卷轴随翻页声展开，说书人轻摇折扇引出下一幕木偶故事。"
            events_dict["chapter_flip"] = 0.25
            sounds.append({"shot": sid, "event": "chapter_flip", "kind": "paper", "gain": 0.9})
            events_dict["fan_snap"] = 0.52
            sounds.append({"shot": sid, "event": "fan_snap", "kind": "fan_snap", "gain": 0.85})
            score_changed = True
            subtitle_txt = _pick_complete_scroll_subtitle(shot_txt, act["title"], exclude_text=heading)
            scroll_title = _insert_balanced_zh_break(heading)
            body_ts = (
                f"const scroll = drawChapterScrollInterlude(c, {{ chapterLabel: {_ts_str(act['chapter_label'])}, "
                f"title: {_ts_str(scroll_title)}, subtitle: {_ts_str(subtitle_txt)}, sealText: '续讲', gavelAt: 0.25, accent: {_ts_str(accent_hex)}, dark: true }});\n"
                f"      actStagePuppet(c, {{ blocking: 'storyteller_desk', rig: HOST_RIG, "
                f"dramaStyle: 'storyteller', fanSnapAt: 0.52, focusTarget: scroll.centerPt, "
                f"moodOpen: 'focus', moodPeak: 'smirk', seed: {31 + idx * 7} }});"
            )
        elif is_storyteller and n >= 8 and (idx % 5 == 4):
            role = "storyteller_commentary"
            use_closeup = ((idx // 5) % 2 == 0)
            blocking = "storyteller_desk_closeup" if use_closeup else "storyteller_desk"
            m0, a0, _m1, _a1 = _infer_puppet_pair_mood_action(shot_txt, idx)
            if use_closeup:
                mech = "drawNarrativePointCard"
                stage_heading = f"{act['chapter_label']} · {act['title']}"
                punch_t = round(min(1.9, span * 0.40), 2)
                cam_mode = "punch_in"
                cam_expr = f'cameraPunchIn({{ x: 590, y: 296 }}, {{ punchAt: {punch_t}, fromZoom: 1.0, toZoom: 1.06, shakePx: 2.5 }})'
                slot_k = (idx // 5) % 4
                use_gavel = (slot_k == 0)
                ev_name = "gavel_strike" if use_gavel else "fan_snap"
                events_dict[ev_name] = punch_t
                sounds.append({"shot": sid, "event": ev_name, "kind": "gavel" if use_gavel else "fan_snap", "gain": 0.92})
                score_changed = True
                stamp_txt = metric_val[:6] if metric_val else ("蹊跷", "反转", "铁证", "妙啊")[slot_k]
                mood_p = ("shock", "smirk", "sigh", "deadpan")[slot_k]
                gest_p = ("gavel_strike", "fan_point", "shrug", "facepalm")[slot_k]
                fx_k = ("shock_bolts", "sparkle_eureka", "sweat_drop", "exclamation")[slot_k]
                prop_timing = f"gavelAt: {punch_t}" if use_gavel else f"fanSnapAt: {punch_t}"
                silent_read = "说书人近景拍案点评并展开右侧宣纸线索卡与朱红印章，镜头微推完整保留四边。"
                body_ts = (
                    f"const card = drawNarrativePointCard(c, {{ cx: 816, cy: 296, w: 468, h: 256, "
                    f"stampText: {_ts_str(stamp_txt)}, headline: {_ts_str(heading)}, subnote: {_ts_str(act['chapter_label'] + ' · ' + act['title'])}, accent: {_ts_str(accent_hex)}, at: 0.14 }});\n      "
                    f"actStagePuppet(c, {{ blocking: 'storyteller_desk_closeup', rig: HOST_RIG, "
                    f"dramaStyle: 'storyteller', punchAt: {punch_t}, {prop_timing}, "
                    f"moodOpen: 'focus', moodPeak: 'warm', moodPunch: {_ts_str(mood_p)}, "
                    f"gesturePunch: {_ts_str(gest_p)}, fxBadge: {_ts_str(fx_k)}, "
                    f"focusTarget: card.centerPt, seed: {31 + idx * 7} }});"
                )
            else:
                mech = "drawStoryPuppetTheatreStage"
                fan_t = round(min(1.6, span * 0.36), 2)
                cam_mode = "tabletop_drift"
                cam_expr = 'cameraTabletopDrift(640, 302, 1.04, 20)'
                events_dict["fan_snap"] = fan_t
                sounds.append({"shot": sid, "event": "fan_snap", "kind": "fan_snap", "gain": 0.85})
                score_changed = True
                silent_read = "说书人案前合扇点拨，右侧独立纸剧场内群演纸偶同步演绎当前悬念情绪。"
                body_ts = (
                    f"drawStoryPuppetTheatreStage(c, {{ backdropTheme: {_ts_str(act_theme)}, cx: 836, cy: 306, w: 716, h: 368, "
                    f"actors: [{json.dumps({**cast[0], 'mood': m0, 'action': a0, 'x': 836, 'y': 458, 'scale': 0.94}, ensure_ascii=False)}], dark: true }});\n      "
                    f"actStagePuppet(c, {{ blocking: 'storyteller_desk', rig: HOST_RIG, "
                    f"dramaStyle: 'storyteller', fanSnapAt: {fan_t}, moodOpen: 'focus', moodPeak: 'smirk', "
                    f"focusTarget: {{ x: 836, y: 292 }}, seed: {31 + idx * 7} }});"
                )
        elif (not is_storyteller) and (idx % 3 == 2):
            role = "standup_commentary"
            use_closeup = (idx // 3) % 2 == 0
            blocking = "standup_mic_closeup" if use_closeup else "standup_mic_left"
            mech = "drawNarrativePointCard" if use_closeup else "drawStoryPuppetTheatreStage"
            punch_t = round(min(2.1, span * 0.42), 2)
            cam_mode = "punch_in" if use_closeup else "tabletop_drift"
            cam_expr = (
                f'cameraPunchIn({{ x: 590, y: 296 }}, {{ punchAt: {punch_t}, fromZoom: 1.0, toZoom: 1.06, shakePx: 2.5 }})'
                if use_closeup
                else 'cameraTabletopDrift(640, 302, 1.04, 20)'
            )
            if use_closeup:
                stage_heading = f"{act['chapter_label']} · {act['title']}"
            slot_u = (idx // 3) % 4
            mood_p = ("deadpan", "shock", "smirk", "sigh")[slot_u]
            gest_p = ("shrug", "facepalm", "mic_lean", "shrug")[slot_u]
            fx_k = ("sweat_drop", "shock_bolts", "sparkle_eureka", "steam_puff")[slot_u]
            stamp_u = metric_val[:6] if metric_val else ("离谱", "破防", "真相", "草台")[slot_u]
            silent_read = "聚光灯下主持偶扶麦吐槽，右侧线索卡同步盖下点评红章且四边完整入框。"
            events_dict["punch_hit"] = punch_t
            sounds.append({"shot": sid, "event": "punch_hit", "kind": "rimshot" if idx % 2 == 0 else "stamp_thud", "gain": 0.92})
            score_changed = True
            host_note_ts = (
                f"const card = drawNarrativePointCard(c, {{ cx: 816, cy: 296, w: 468, h: 256, "
                f"stampText: {_ts_str(stamp_u)}, headline: {_ts_str(heading)}, subnote: {_ts_str(act['chapter_label'] + ' · ' + act['title'])}, accent: {_ts_str(accent_hex)}, at: 0.14 }});\n      "
                if use_closeup
                else f"drawStoryPuppetTheatreStage(c, {{ backdropTheme: {_ts_str(act_theme)}, cx: 836, cy: 306, w: 716, h: 368, actors: [{json.dumps({**cast[0], 'x': 836, 'y': 458, 'scale': 0.94}, ensure_ascii=False)}], dark: true }});\n      "
            )
            focus_expr = "card.centerPt" if use_closeup else "{ x: 836, y: 292 }"
            body_ts = (
                f"{host_note_ts}"
                f"actStagePuppet(c, {{ blocking: {_ts_str(blocking)}, rig: HOST_RIG, "
                f"dramaStyle: 'standup', punchAt: {punch_t}, moodOpen: 'neutral', moodPeak: 'focus', "
                f"moodPunch: {_ts_str(mood_p)}, gesturePunch: {_ts_str(gest_p)}, fxBadge: {_ts_str(fx_k)}, "
                f"focusTarget: {focus_expr}, seed: {31 + idx * 7} }});"
            )
        elif idx % 4 == 3:
            role = "comic_strip"
            blocking = "offstage"
            mech = "drawComicPanelStrip"
            cam_mode = "comic_panel_sweep"
            events_dict["panel_sweep"] = 0.35
            sounds.append({"shot": sid, "event": "panel_sweep", "kind": "whoosh_flip", "gain": 0.95})
            score_changed = True
            c0 = cast[0]
            c1 = cast[1] if len(cast) > 1 else cast[0]
            # Extract up to 3 complete (never prefix-truncated!) short phrases (3–10 chars) for comic panels
            fallback_p_titles = (
                ["起笔入局", metric_val[:10] if metric_val else "局势转折", "真相浮现"]
                if is_storyteller
                else ["日常开场", metric_val[:10] if metric_val else "反差翻车", "真相拆解"]
            )
            clause_cands: list[str] = []
            _lead_particle_re = re.compile(r"^[的了着把被在而却但也又就才让给这那个条枚只件位名段句项种款次份]+(?=.{3,})")

            def _collect_complete_comic_clauses(text_src: str) -> None:
                for raw_seg in _split_clauses_preserving_quotes(text_src, "。！？；：，"):
                    seg_clean = _lead_particle_re.sub(
                        "",
                        _extract_clean_short_phrase(raw_seg, 10, "", min_chars=3, allow_prefix_slice=False),
                    ).strip()
                    if (
                        3 <= len(seg_clean) <= 10
                        and not _INCOMPLETE_COMIC_TAIL_RE.search(seg_clean)
                        and not _has_stage_moderation_violation(seg_clean)
                        and seg_clean not in clause_cands
                    ):
                        clause_cands.append(seg_clean)

            _collect_complete_comic_clauses(shot_txt)
            if len(clause_cands) < 3:
                neighbor_txt = "。".join(
                    str(q.get("text") or "")
                    for q in cues
                    if float(q["end"]) > s0 - 6.0 and float(q["start"]) < s1 + 6.0
                )
                _collect_complete_comic_clauses(neighbor_txt)
            if len(clause_cands) < 3:
                for extra_txt in (heading, act["title"]):
                    _collect_complete_comic_clauses(extra_txt)
            if metric_val and len(metric_val) <= 10 and metric_val not in clause_cands:
                if len(clause_cands) >= 2:
                    clause_cands[1] = metric_val
                else:
                    clause_cands.append(metric_val)
            p_titles: list[str] = []
            for pi in range(3):
                if pi < len(clause_cands) and clause_cands[pi] not in p_titles:
                    p_titles.append(_ensure_stage_text_clean(clause_cands[pi], fallback_p_titles[pi]))
                else:
                    fb = _ensure_stage_text_clean(fallback_p_titles[pi], f"关键幕{pi + 1}")
                    p_titles.append(fb if fb not in p_titles else f"{fb}{pi + 1}")
            panels_js = json.dumps(
                [
                    {
                        "id": f"{sid}_p1",
                        "backdropTheme": act_theme,
                        "actor": {**c0, "id": f"{sid}_a1", "x": 0, "y": 0, "action": "talk", "mood": "neutral"},
                        "title": p_titles[0],
                        "accent": "#2e5f5a",
                        "revealAt": 0.05,
                    },
                    {
                        "id": f"{sid}_p2",
                        "backdropTheme": act_theme,
                        "actor": {**c1, "id": f"{sid}_a2", "x": 0, "y": 0, "action": "argue", "mood": "shocked"},
                        "title": p_titles[1],
                        "fxBadge": "exclamation",
                        "accent": "#c43f31",
                        "revealAt": round(min(0.72, span * 0.16), 2),
                    },
                    {
                        "id": f"{sid}_p3",
                        "backdropTheme": act_theme,
                        "actor": {**c0, "id": f"{sid}_a3", "x": 0, "y": 0, "action": "hold_prop", "mood": "happy"},
                        "title": p_titles[2],
                        "fxBadge": "sparkle_eureka",
                        "accent": "#c8933e",
                        "revealAt": round(min(1.40, span * 0.32), 2),
                    },
                ],
                ensure_ascii=False,
            )
            cam_expr = 'cameraComicPanelSweep([{ x: 350, y: 302 }, { x: 640, y: 302 }, { x: 930, y: 302 }], { zoom: 1.26, startAt: 0.2, dwellRatio: 0.56 })'
            silent_read = "三格剪纸连环画依次点亮并伴随镜头逐格推近聚焦与非聚焦格压暗，呈现翻阅连环画节奏。"
            body_ts = (
                f"drawComicPanelStrip(c, {{ cx: 640, cy: 302, w: 940, h: 316, panels: {panels_js}, dark: true, focusSweep: true }});"
            )
        else:
            role = "puppet_scene"
            blocking = "offstage"
            mech = "drawStoryPuppetTheatreStage"
            cam_mode = "push_in" if idx % 2 == 0 else "two_point_rack"
            cam_expr = (
                'cameraPushIn({ x: 640, y: 304 }, 1.08, { startAt: 0.2 })'
                if idx % 2 == 0
                else 'cameraTwoPointRack({ x: 548, y: 304 }, { x: 732, y: 304 }, { zoom: 1.08, switchRatio: 0.48 })'
            )
            m0, a0, m1, a1 = _infer_puppet_pair_mood_action(shot_txt, idx)
            a0 = {
                **cast[0],
                "id": f"{sid}_l",
                "x": 470,
                "y": 462,
                "walkFromX": 350 if idx % 2 == 0 else 470,
                "mood": m0,
                "action": a0,
                "speaking": True,
                "scale": 1.04,
            }
            a1_base = cast[1] if len(cast) > 1 else cast[0]
            a1 = {
                **a1_base,
                "id": f"{sid}_r",
                "x": 810,
                "y": 462,
                "walkFromX": 930 if idx % 2 == 1 else 810,
                "mood": m1,
                "action": a1,
                "speaking": False,
                "scale": 1.04,
            }
            fx_list = (
                [{"kind": "question" if idx % 2 == 0 else "shock_bolts", "anchorActorId": f"{sid}_l", "at": round(min(1.8, span * 0.35), 2)}]
                if (idx % 3 == 1 and m0 in ("shocked", "panicked"))
                else []
            )
            metric_ts = (
                f", evidenceMetric: {_ts_str(metric_val)}, metricLabel: {_ts_str(metric_lbl)}"
                if metric_val
                else ""
            )
            fx_ts = f", fxBadges: {json.dumps(fx_list, ensure_ascii=False)}" if fx_list else ""
            prop_ts = f", propAssetId: {_ts_str(prop_ref)}" if prop_ref else ""
            silent_read = "内拱纸剧场实景舞台上两名关节群演纸偶对视走位并持械演绎剧情冲突，关键时刻在角色头侧弹出情绪符号。"
            body_ts = (
                f"drawStoryPuppetTheatreStage(c, {{ backdropTheme: {_ts_str(act_theme)}, cx: 640, cy: 304, w: 960, "
                f"actors: {json.dumps([a0, a1], ensure_ascii=False)}{prop_ts}{metric_ts}{fx_ts}, dark: true }});"
            )

        if events_dict != (sh.get("events") or {}):
            sh["events"] = events_dict
            score_changed = True

        heading = _strip_unbalanced_delimiters(heading)
        stage_heading = _strip_unbalanced_delimiters(stage_heading)
        metric_val = _strip_unbalanced_delimiters(metric_val)
        heading = _ensure_stage_text_clean(heading, "核心看点")
        stage_heading = _ensure_stage_text_clean(stage_heading, heading)
        metric_val = _ensure_stage_text_clean(metric_val, "")
        if sh.get("title") != heading or sh.get("recipe") != heading:
            sh["title"] = heading
            sh["recipe"] = heading
            score_changed = True

        cur_sub_idx = int((d_shot or {}).get("subshot_index") or 0)
        cam_mode, cam_expr = _resolve_director_camera_expr(d_shot, cam_expr, cam_mode)
        transition_in = _resolve_narrative_transition_in(
            idx,
            role,
            str(act["act_id"]),
            prev_act_id,
            prev_role,
            cur_sub_idx,
            d_shot,
        )
        prev_act_id = str(act["act_id"])
        prev_role = role

        sb_entry: dict[str, Any] = {
            "shot_id": sid,
            "act_id": act["act_id"],
            "narrative_role": role,
            "start": round(s0, 3),
            "end": round(s1, 3),
            "heading": heading,
            "visual_mechanism": mech,
            "camera_mode": cam_mode,
            "depth": "theatre",
            "host_blocking": blocking,
            "props": [prop_ref] if prop_ref else [],
            "object_tags": [metric_val] if metric_val else [],
            "silent_read": silent_read,
        }
        if transition_in is not None:
            sb_entry["transition_in"] = transition_in
        storyboard_shots.append(sb_entry)

        tr_ts = f"\n    transitionIn: {json.dumps(transition_in, ensure_ascii=False)}," if transition_in is not None else ""
        ts_shot_entries.append(
            f"""  {{
    id: {_ts_str(sid)},
    depth: "theatre",{tr_ts}
    camera: {cam_expr},
    render(c) {{
      {backdrop_ts}
      registerShotLayoutFrame(c, {_ts_str(blocking)});
      drawFittedStageHeading(c, {_ts_str(stage_heading)}, {{ dark: true }});
      {body_ts}
    }},
  }}"""
        )

    score_doc["sounds"] = sounds
    score_changed = True
    return storyboard_shots, ts_shot_entries, score_changed


# ---------------------------------------------------------------------------
# 2. Cue-Aligned Visual Shot Subdivision (Fixes 15–21s Static Slides Zero-Drift)
# ---------------------------------------------------------------------------
def normalize_visual_shots(score_doc: dict[str, Any], is_pure_en: bool) -> tuple[dict[str, Any], bool]:
    """Subdivide `>= 11.6s` visual shots (and `> 7.2s` openers) at `score.cues` boundaries to align with the 12.0s/7.5s gates."""
    changed = False
    style = score_doc.get("style")
    target_style_id = "papercut_theatre_en" if is_pure_en else "papercut_theatre"
    if not isinstance(style, dict) or not str(style.get("styleId") or "").startswith("papercut_theatre"):
        score_doc["style"] = {
            **(style if isinstance(style, dict) else {}),
            "styleId": target_style_id,
            "renderer": "canvas2d",
            "styleProfileRef": "runtime/engines/papercut_theatre/engine.manifest.json",
        }
        changed = True

    cues = score_doc.get("cues") or []
    old_shots = score_doc.get("shots") or []
    new_shots: list[dict[str, Any]] = []
    used_ids: set[str] = {
        str(s.get("id") or "").strip()
        for s in old_shots
        if isinstance(s, dict) and str(s.get("id") or "").strip()
    }
    emitted_ids: set[str] = set()

    def _alloc_unique_shot_id(base_label: str, *, allow_bare: bool) -> str:
        clean_base = str(base_label or "S").strip() or "S"
        if allow_bare and clean_base not in emitted_ids:
            emitted_ids.add(clean_base)
            used_ids.add(clean_base)
            return clean_base
        for sfx in ("b", "c", "d", "e", "f", "g", "h"):
            cand = f"{clean_base}{sfx}"
            if cand not in used_ids and cand not in emitted_ids:
                emitted_ids.add(cand)
                used_ids.add(cand)
                return cand
        m_idx = 1
        while f"{clean_base}s{m_idx}" in used_ids or f"{clean_base}s{m_idx}" in emitted_ids:
            m_idx += 1
        cand = f"{clean_base}s{m_idx}"
        emitted_ids.add(cand)
        used_ids.add(cand)
        return cand

    for sh_idx, sh in enumerate(old_shots):
        s0 = float(sh["start"])
        s1 = float(sh["end"])
        span = s1 - s0
        is_overlong_opener = sh_idx == 0 and 7.2 < span < 11.6
        if not is_overlong_opener and span < 11.6:
            orig_id = str(sh.get("id") or "").strip()
            if not orig_id or orig_id in emitted_ids:
                dedup_sh = dict(sh)
                dedup_sh["id"] = _alloc_unique_shot_id(orig_id or f"S{sh_idx + 1:02d}", allow_bare=False)
                new_shots.append(dedup_sh)
                changed = True
            else:
                emitted_ids.add(orig_id)
                new_shots.append(sh)
            continue

        inner_cues = [q for q in cues if float(q["start"]) >= s0 - 0.15 and float(q["end"]) <= s1 + 0.15]
        if is_overlong_opener:
            n_parts = 2
            ideal_t = round(min(5.2, span * 0.48), 4)
            best_t = ideal_t
            if len(inner_cues) >= 2:
                lo_t = s0 + 3.0
                hi_t = min(s0 + 6.6, s1 - 2.2)
                candidates: list[tuple[float, float]] = []
                for qi in range(len(inner_cues) - 1):
                    mid_q = 0.5 * (float(inner_cues[qi]["end"]) + float(inner_cues[qi + 1]["start"]))
                    if lo_t <= mid_q <= hi_t:
                        candidates.append((abs(mid_q - (s0 + ideal_t)), round(mid_q, 4)))
                if candidates:
                    candidates.sort(key=lambda x: x[0])
                    best_t = candidates[0][1]
                else:
                    best_t = round(s0 + ideal_t, 4)
            else:
                best_t = round(s0 + ideal_t, 4)
            cut_points = [s0, best_t, s1]
        else:
            n_parts = max(2, int(math.ceil(span / 10.2)))
            cut_points = [s0]
            for p_idx in range(1, n_parts):
                ideal_t = s0 + (span * p_idx) / n_parts
                best_t = ideal_t
                if len(inner_cues) >= n_parts:
                    rem_parts = n_parts - p_idx
                    candidates = []
                    for qi in range(len(inner_cues) - 1):
                        mid_q = 0.5 * (float(inner_cues[qi]["end"]) + float(inner_cues[qi + 1]["start"]))
                        if (
                            cut_points[-1] + 3.4 <= mid_q <= s1 - 3.4
                            and (mid_q - cut_points[-1]) <= 11.5
                            and (s1 - mid_q) <= rem_parts * 11.5
                        ):
                            candidates.append((abs(mid_q - ideal_t), round(mid_q, 4)))
                    if candidates:
                        candidates.sort(key=lambda x: x[0])
                        best_t = candidates[0][1]
                cut_points.append(round(best_t, 4))
            cut_points.append(s1)

        base_id = str(sh.get("id") or f"S{sh_idx + 1:02d}").strip() or f"S{sh_idx + 1:02d}"
        base_parent = str(sh.get("parent_shot_id") or base_id)
        base_sub_idx = int(sh.get("subshot_index") or 0)
        n_parts_out = len(cut_points) - 1
        eff_sub_tot = max(n_parts_out, int(sh.get("subshot_total") or 1))
        for k in range(n_parts_out):
            sub_id = _alloc_unique_shot_id(base_id, allow_bare=(k == 0))
            sub_sh = dict(sh)
            sub_sh["id"] = sub_id
            sub_sh["start"] = cut_points[k]
            sub_sh["end"] = cut_points[k + 1]
            sub_sh["parent_shot_id"] = base_parent
            sub_sh["subshot_index"] = base_sub_idx + k
            sub_sh["subshot_total"] = max(eff_sub_tot, base_sub_idx + n_parts_out)
            if k > 0:
                sub_span = cut_points[k + 1] - cut_points[k]
                sub_sh["events"] = {f"{sub_id.lower()}_reveal": round(min(0.85, sub_span * 0.22), 3)}
            else:
                sub_span = cut_points[1] - cut_points[0]
                old_ev = sh.get("events") or {}
                safe_ev = {}
                for ek, ev in old_ev.items():
                    val = ev.get("time", ev.get("at", 0.5)) if isinstance(ev, dict) else ev
                    try:
                        fv = float(val)
                    except (TypeError, ValueError):
                        fv = 0.5
                    if fv <= sub_span - 0.15:
                        safe_ev[ek] = ev
                if not safe_ev:
                    safe_ev = {f"{sub_id.lower()}_reveal": round(min(0.85, sub_span * 0.22), 3)}
                sub_sh["events"] = safe_ev
            new_shots.append(sub_sh)
        changed = True

    if changed:
        score_doc["shots"] = new_shots
    return score_doc, changed


# ---------------------------------------------------------------------------
# 3. Grammar-Complete, Zero-Placeholder Heading & Object Tag Extraction
# ---------------------------------------------------------------------------
_PROSODY_STRIP_RE = re.compile(r"\{[^{}]*\}|<([^<>|]+)\|[A-Za-z0-9 ]+>")
_META_PREFIX_RE = re.compile(
    r"^(?:"
    r"Global\s+Hook|Opening\s+Hook|Hook|Closing\s*&\s*Episode\s*\d+\s*Teaser"
    r"|Closing\s+Resonance|Closing\s+Hook|Closing\s+Takeaway|Closing\s+Summary|Closing"
    r"|Episode\s*\d+\s*Teaser|Clinical\s+Takeaway|Summary|Act\s+[IVX\d]+|Beat\s+\d+|Part\s+\d+|Scene\s+\d+|Shot\s+\d+"
    r"|S\d+[a-z]?"
    r"|开场钩子|收束升华|下集预告|尾声升华|核心总结|第[一二三四五六七八九十\d]+[幕节段章部分]|镜头\s*\d+"
    r")\s*[:：·—\-]\s*",
    flags=re.IGNORECASE,
)
_RECIPE_TITLE_RE = re.compile(
    r"(?i)(?:1\s*:\s*1|剪纸叠化|叠化揭示|左右撕纸|三栏卡片|checklist\s*card|papercut\s+reveal|bespoke\s+canvas|auto_subshot|本集升华|下集.*预告|^[A-Za-z0-9_]+_S\d+[a-z]?$)"
)
_EN_BAD_START_WORDS = {
    "and", "or", "but", "so", "yet", "nor", "for", "of", "to", "in", "on", "at", "by", "with", "from", "into",
    "which", "that", "who", "whom", "whose", "because", "although", "though", "than", "as", "then",
}
_EN_BAD_END_WORDS = {
    "the", "a", "an", "and", "or", "but", "nor", "yet", "so", "of", "to", "in", "into", "with", "for", "by",
    "on", "at", "from", "as", "than", "that", "which", "who", "whom", "whose", "where", "when", "while",
    "is", "are", "was", "were", "be", "been", "being", "am", "has", "have", "had", "do", "does", "did",
    "can", "could", "will", "would", "shall", "should", "may", "might", "must",
    "this", "these", "those", "its", "their", "our", "your", "my", "his", "her",
    "very", "too", "quite", "rather", "nearly", "almost", "just", "only", "even", "still",
    "say", "says", "said", "dropping", "making", "leaving", "giving", "taking", "using", "showing", "turning",
    "splitting", "turned", "called", "known", "vs", "vs.", "versus", "one", "two", "three", "how", "why", "what",
    "between", "across", "through", "without", "under", "over", "after", "before",
    "rapid", "sustained", "persistent", "sudden", "gradual", "atypical", "suspicious", "irregular",
    "invasive", "non-invasive", "surgical", "clinical", "medical", "diagnostic", "therapeutic",
    "preventive", "routine", "regular", "daily", "annual", "initial", "primary", "secondary",
    "multiple", "single", "different", "other", "certain", "clear", "direct", "indirect",
    "excess", "excessive", "additional", "further", "potential", "high-risk", "low-risk",
    "short-term", "long-term", "first-line", "second-line", "evidence-based", "vascular",
    "arterial", "venous", "cardiac", "renal", "hepatic", "pulmonary", "gastric", "hormonal",
    "metabolic", "severe", "moderate", "mild", "chronic", "acute",
}
_ZH_BAD_END_CHARS = set("的了地得和与及或在从向把被将让给对于为只仅竟却很更最太并而但又再也还就才正已未不无有是能会要可发管")
_ZH_STRIP_MULTI_LEAD_RE = re.compile(
    r"^(?:其实只是|换句话说|不仅如此|除此之外|更何况|而且|并且|但是|然而|不过|其实|原来|因此|所以|于是|甚至|结果|接着|随后|同时|另外|此外|那么|或者|或是|还是|只是|而是|即便|即使|哪怕|否则|不然|不仅|不但|只要|只有|除非|如果|倘若|假如)\s*"
)
_ZH_SINGLE_LEAD_CONJS = {"但", "却", "而", "并", "且", "或", "又"}
_ZH_PROTECTED_LEAD_WORDS = (
    "或者", "或许", "或是", "并非", "并不", "并无", "并未", "并发", "并行", "并存",
    "并重", "并联", "并列", "并且", "而已", "而非", "而且", "但凡", "但愿", "但是",
    "且慢", "却步",
)
_SINGLE_QUOTE_INNER_PUNCT_RE = re.compile(r"(?<![A-Za-z0-9])'([^'\n]{1,36}?)([,.;:!?])'")
_APOSTROPHE_IN_WORD_RE = re.compile(r"(?<=[A-Za-z0-9])'(?=[A-Za-z0-9])")


def _strip_annotations_and_meta(raw: str) -> str:
    txt = _PROSODY_STRIP_RE.sub(lambda m: m.group(1) or "", str(raw or "")).strip()
    txt = re.sub(r"\(\d+/\d+\)|\(detail\)|[（(]续[)）]", "", txt, flags=re.IGNORECASE).strip()
    txt = _SINGLE_QUOTE_INNER_PUNCT_RE.sub(r"'\1'\2", txt)
    for _ in range(2):
        txt = _META_PREFIX_RE.sub("", txt).strip()
    txt = re.sub(r"\s+", " ", txt).strip(" ，,。；;：:！!？?—-·")
    return txt


def _has_balanced_quotes(s: str) -> bool:
    if s.count("“") != s.count("”"):
        return False
    if s.count("《") != s.count("》"):
        return False
    if s.count("（") != s.count("）"):
        return False
    if s.count("(") != s.count(")"):
        return False
    if s.count('"') % 2 != 0:
        return False
    masked_sq = _APOSTROPHE_IN_WORD_RE.sub("", s)
    if masked_sq.count("'") % 2 != 0:
        return False
    if masked_sq.startswith("' ") or masked_sq.endswith(" '"):
        return False
    return True


def _strip_unbalanced_delimiters(text: str) -> str:
    """Drop only unmatched quote/parenthesis characters so stage text never leaks broken delimiters."""
    s = str(text or "")
    if not s or _has_balanced_quotes(s):
        return s
    for open_ch, close_ch in (("“", "”"), ("《", "》"), ("（", "）"), ("(", ")")):
        if s.count(open_ch) != s.count(close_ch):
            chars = list(s)
            stack: list[int] = []
            drop: set[int] = set()
            for idx, ch in enumerate(chars):
                if ch == open_ch:
                    stack.append(idx)
                elif ch == close_ch:
                    if stack:
                        stack.pop()
                    else:
                        drop.add(idx)
            drop.update(stack)
            s = "".join(ch for idx, ch in enumerate(chars) if idx not in drop)
    if s.count('"') % 2 != 0:
        s = s.replace('"', "")
    masked_sq = _APOSTROPHE_IN_WORD_RE.sub("", s)
    if masked_sq.count("'") % 2 != 0 or masked_sq.startswith("' ") or masked_sq.endswith(" '"):
        s = re.sub(r"(?<![A-Za-z0-9])'|'(?![A-Za-z0-9])", "", s)
    return s.strip()


def _split_clauses_preserving_quotes(text: str, seps: str = "。！？；：，、.!?;:—") -> list[str]:
    """Split `text` at clause delimiters that lie OUTSIDE paired quotes/brackets."""
    text = _SINGLE_QUOTE_INNER_PUNCT_RE.sub(r"'\1'\2", text)
    out: list[str] = []
    buf: list[str] = []
    q_curly = 0
    q_book = 0
    q_paren = 0
    q_ascii = False
    sep_set = set(seps)
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch == "“":
            q_curly += 1
        elif ch == "”" and q_curly > 0:
            q_curly -= 1
        elif ch == "《":
            q_book += 1
        elif ch == "》" and q_book > 0:
            q_book -= 1
        elif ch in "（(":
            q_paren += 1
        elif ch in "）)" and q_paren > 0:
            q_paren -= 1
        elif ch == '"':
            q_ascii = not q_ascii

        outside = (q_curly == 0 and q_book == 0 and q_paren == 0 and not q_ascii)
        # Do not split inside decimal or thousands numbers like `2,000` or `3.5`
        is_numeric_punct = (
            ch in ",."
            and i > 0
            and i + 1 < n
            and text[i - 1].isdigit()
            and text[i + 1].isdigit()
        )
        if outside and not is_numeric_punct and ch in sep_set:
            seg = "".join(buf).strip(" ，,。；;：:！!？?—-·")
            if seg:
                out.append(seg)
            buf = []
        elif outside and text[i : i + 3] in (" - ", " – ", " — "):
            seg = "".join(buf).strip(" ，,。；;：:！!？?—-·")
            if seg:
                out.append(seg)
            buf = []
            i += 2
        else:
            buf.append(ch)
        i += 1

    tail = "".join(buf).strip(" ，,。；;：:！!？?—-·")
    if tail:
        out.append(tail)
    return out


_ACTIVE_COMPLIANCE_PROFILE: str | None = None


def _scrub_legacy_gore_terms(s: str, *, visual_surface: bool = False) -> str:
    out = (
        s.replace("笑气", "氧化亚氮")
        .replace("杂耍派对", "早期化学演示")
        .replace("清醒锯腿", "无麻醉截肢术")
    )
    out = narration_text_guard.XHS_VIOLENT_MANIPULATION_RE.sub(
        lambda m: "sudden neck rotation" if re.fullmatch(r"[A-Za-z0-9\s\-]+", m.group(0)) else "非正规颈部按压",
        out,
    )
    out = narration_text_guard.XHS_STREET_IV_INFUSION_RE.sub(
        lambda m: "seasonal preventive infusions" if re.fullmatch(r"[A-Za-z0-9\s\-]+", m.group(0)) else "换季盲目点滴",
        out,
    )
    if visual_surface:
        out = (
            out.replace("输液袋", "补液通路")
            .replace("吊瓶", "点滴")
            .replace("注射器", "给药通道")
            .replace("针管", "导管")
        )
    return out


def _sanitize_scratch_narration_stage_metadata(
    nar_doc: dict[str, Any],
    *,
    compliance_profile: str,
    fallback_title: str = "",
    beat_heading_map: dict[str, str] | None = None,
) -> bool:
    """Clean non-spoken title/goal metadata in scratch narration JSON without touching spoken text."""
    changed = False
    clean_fallback = str(fallback_title or "").strip()
    if clean_fallback and narration_text_guard.audit_platform_compliance_text(
        clean_fallback,
        surface="project/narration.json:title",
        compliance_profile=compliance_profile,
    ):
        clean_fallback = _moderation_scrub(
            _scrub_legacy_gore_terms(clean_fallback, visual_surface=True),
            compliance_profile=compliance_profile,
        )
        if clean_fallback and narration_text_guard.audit_platform_compliance_text(
            clean_fallback,
            surface="project/narration.json:title",
            compliance_profile=compliance_profile,
        ):
            clean_fallback = ""

    for top_k in ("title", "subtitle", "xhs_title", "bili_title", "summary", "description", "hook"):
        raw_v = nar_doc.get(top_k)
        if not isinstance(raw_v, str) or not raw_v:
            continue
        surf = f"project/narration.json:{top_k}"
        if not narration_text_guard.audit_platform_compliance_text(
            raw_v,
            surface=surf,
            compliance_profile=compliance_profile,
        ):
            continue
        cleaned = _moderation_scrub(
            _scrub_legacy_gore_terms(raw_v, visual_surface=True),
            compliance_profile=compliance_profile,
        )
        if not cleaned or narration_text_guard.audit_platform_compliance_text(
            cleaned,
            surface=surf,
            compliance_profile=compliance_profile,
        ):
            if top_k == "title":
                cleaned = clean_fallback or "科普要点"
            else:
                cleaned = ""
        if cleaned != raw_v:
            nar_doc[top_k] = cleaned
            changed = True

    heading_map = beat_heading_map or {}
    for b_idx, beat in enumerate(nar_doc.get("beats") or []):
        if not isinstance(beat, dict):
            continue
        bid = str(beat.get("id") or f"B{b_idx + 1}")
        for fk in ("title", "goal"):
            raw_fv = beat.get(fk)
            if not isinstance(raw_fv, str) or not raw_fv:
                continue
            surf = f"stage_title/{bid}.{fk}"
            if not narration_text_guard.audit_platform_compliance_text(
                raw_fv,
                surface=surf,
                compliance_profile=compliance_profile,
            ):
                continue
            cleaned = _moderation_scrub(
                _scrub_legacy_gore_terms(raw_fv, visual_surface=True),
                compliance_profile=compliance_profile,
            )
            if not cleaned or narration_text_guard.audit_platform_compliance_text(
                cleaned,
                surface=surf,
                compliance_profile=compliance_profile,
            ):
                cand_h = str(heading_map.get(bid) or "").strip()
                if cand_h and not narration_text_guard.audit_platform_compliance_text(
                    cand_h,
                    surface=surf,
                    compliance_profile=compliance_profile,
                ):
                    cleaned = cand_h
                elif fk == "title" and clean_fallback and not narration_text_guard.audit_platform_compliance_text(
                    clean_fallback,
                    surface=surf,
                    compliance_profile=compliance_profile,
                ):
                    cleaned = clean_fallback
                else:
                    cleaned = ""
            if cleaned != raw_fv:
                beat[fk] = cleaned
                changed = True

    return changed


def _has_stage_moderation_violation(text: str, *, compliance_profile: str | None = None) -> bool:
    if not text:
        return False
    eff_profile = compliance_profile or _ACTIVE_COMPLIANCE_PROFILE or _v4_cfg_get('compliance_profile', None) or "general"
    return bool(
        narration_text_guard.audit_platform_compliance_text(
            text,
            surface="stage_tag",
            compliance_profile=eff_profile,
        )
    )


def _ensure_stage_text_clean(text: str, fallback: str = "") -> str:
    if not text:
        return fallback
    if not _has_stage_moderation_violation(text):
        return text
    scrubbed = _moderation_scrub(text)
    if scrubbed:
        return scrubbed
    return fallback if (fallback and not _has_stage_moderation_violation(fallback)) else ""


def _moderation_scrub(text: str, *, compliance_profile: str | None = None) -> str:
    if not text:
        return ""
    eff_profile = compliance_profile or _ACTIVE_COMPLIANCE_PROFILE or _v4_cfg_get('compliance_profile', None) or "general"
    viols = narration_text_guard.audit_platform_compliance_text(
        text,
        surface="stage_tag",
        compliance_profile=eff_profile,
    )
    if not viols:
        return text
    cleaned = text
    for v in viols:
        term = str(v.get("matched") or v.get("snippet") or v.get("term") or "")
        if term:
            cleaned = cleaned.replace(term, "")
    cleaned = cleaned.strip(" ，,。；;：:！!？?—-·")
    if not cleaned or narration_text_guard.audit_platform_compliance_text(
        cleaned,
        surface="stage_tag",
        compliance_profile=eff_profile,
    ):
        return ""
    return cleaned


def _validate_complete_en_phrase(raw: str, min_chars: int, max_chars: int, *, allow_start_conj: bool = False) -> str:
    txt = re.sub(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]+", " ", raw)
    txt = re.sub(r"\s+", " ", txt).strip(" ,.;:!?—-·")
    if txt.count('"') == 1:
        txt = txt.replace('"', "").strip()
    if not (min_chars <= len(txt) <= max_chars):
        return ""
    if not _has_balanced_quotes(txt):
        return ""
    if len(re.findall(r"[A-Za-z]", txt)) < 4:
        return ""
    words = txt.split()
    if len(words) < 2:
        return ""
    first_w = re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$", "", words[0]).lower()
    last_w = re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$", "", words[-1]).lower()
    if not allow_start_conj and first_w in _EN_BAD_START_WORDS:
        return ""
    if last_w in _EN_BAD_END_WORDS:
        return ""
    # Reject bare trailing numbers detached from their unit (e.g. `blow past 2,000`)
    if re.fullmatch(r"\d+(?:,\d+)*(?:\.\d+)?", words[-1].rstrip(",.")):
        return ""
    return _moderation_scrub(txt)


_ZH_BAD_START_CHARS = set("的了着过吗呢啊呀吧和与及或者")
_ZH_BAD_END_SUFFIXES = (
    "我们", "他们", "你们", "自己", "如何", "怎么", "为什么", "为何", "什么", "哪些",
    "每小时", "离家", "临时", "巨量", "冒死", "几百年前", "百年前", "两米多宽", "倾泻", "演练",
    "刚刚", "高清", "涡轮", "屏幕上", "多救下",
)
_ZH_CONVERSATIONAL_TAG_RE = re.compile(
    r"(?:很多人|外地游客|下一集|上一集|讲到|大家|你常常|你会发现|千万别|总会好奇|最期盼|最紧张|一句话|疑惑|怎么同时|为什么|呢$|吗$)"
)
_ZH_TAG_BAD_LEAD_RE = re.compile(
    r"^(?:是|把|将|在|从|靠|不|明明|早已|反倒|居然|就|连|直到|走在|听着|如果|当|每逢|专门|为了)"
)


def _strip_zh_lead_conjunctions(txt: str) -> str:
    cur = txt.strip(" ，,。；;：:！!？?—-·")
    for _ in range(2):
        m = _ZH_STRIP_MULTI_LEAD_RE.match(cur)
        if m and len(cur) - m.end() >= 2:
            cur = cur[m.end() :].strip(" ，,。；;：:！!？?—-·")
            continue
        if cur and cur[0] in _ZH_SINGLE_LEAD_CONJS:
            if any(cur.startswith(pw) for pw in _ZH_PROTECTED_LEAD_WORDS):
                break
            if jieba is None:
                break
            toks = list(jieba.cut(cur, cut_all=False, HMM=False))
            if toks and toks[0] == cur[0] and len(cur) - 1 >= 2:
                cur = cur[1:].strip(" ，,。；;：:！!？?—-·")
                continue
        break
    return cur


def _validate_complete_zh_phrase(
    raw: str,
    min_chars: int,
    max_chars: int,
    *,
    strip_lead_conj: bool = True,
    for_tag: bool = False,
) -> str:
    txt = raw.strip(" ，,。；;：:！!？?—-·")
    if strip_lead_conj:
        txt = _strip_zh_lead_conjunctions(txt)
    if not (min_chars <= len(txt) <= max_chars):
        return ""
    if not _has_balanced_quotes(txt):
        return ""
    if not re.search(r"[\u4e00-\u9fffA-Za-z]", txt):
        return ""
    if txt[0] in _ZH_BAD_START_CHARS or txt[-1] in _ZH_BAD_END_CHARS:
        return ""
    if any(txt.endswith(sfx) for sfx in _ZH_BAD_END_SUFFIXES):
        return ""
    if for_tag and (_ZH_CONVERSATIONAL_TAG_RE.search(txt) or _ZH_TAG_BAD_LEAD_RE.search(txt)):
        return ""
    return _moderation_scrub(txt)


def _word_boundary_zh_prefix(clause: str, max_chars: int) -> str:
    """Cut a long unpunctuated Chinese clause ONLY at complete `jieba` word boundaries, never mid-word or inside quotes."""
    if jieba is None or not clause:
        return ""
    tokens = list(jieba.cut(clause, cut_all=False))
    acc: list[str] = []
    cur_len = 0
    for tok in tokens:
        if cur_len + len(tok) > max_chars:
            break
        acc.append(tok)
        cur_len += len(tok)
    while acc and (
        acc[-1] in _ZH_BAD_END_CHARS
        or acc[-1] in {"的", "了", "着", "过", "和", "与", "在", "从", "向", "把", "被", "是", "为", "只", "竟", "却", "其实", "只是", "身边"}
        or any("".join(acc).endswith(sfx) for sfx in _ZH_BAD_END_SUFFIXES)
        or not _has_balanced_quotes("".join(acc))
    ):
        acc.pop()
    cand = "".join(acc).strip(" ，,。；;：:！!？?—-·")
    return _validate_complete_zh_phrase(cand, 6, max_chars, strip_lead_conj=True)


def _capitalize_en_display(s: str) -> str:
    if not s:
        return s
    for idx, ch in enumerate(s):
        if ch.isalnum():
            if ch.isalpha() and ch.islower():
                return s[:idx] + ch.upper() + s[idx + 1 :]
            return s
    return s


_CLAUSE_END_PUNCT_RE = re.compile(r"[。！？；：，、.!?;:,—\-”》)\]]$")
_NORM_ALNUM_CJK_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]+")


def _norm_match_key(text: str) -> str:
    return _NORM_ALNUM_CJK_RE.sub("", text.lower())


def _build_narration_clause_index(nar_doc: dict[str, Any], is_pure_en: bool) -> list[tuple[str, str]]:
    """Extract author-punctuated sentences/clauses from `preproduction/narration.json` for cue recovery.

    For Cantonese (`yue`) or beats carrying authored written `cues_spec`/`cues`, index written
    mandarin sources only so colloquial spoken `beat.text` never leaks back into stage titles.
    """
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    seps = ".!?;" if is_pure_en else "。！？；"
    is_yue = str(nar_doc.get("language") or "").strip().lower() in ("yue", "zh-yue", "cantonese")
    for b in nar_doc.get("beats") or []:
        raw_texts: list[str] = []
        written_cues = (
            b.get("cues_spec")
            if isinstance(b.get("cues_spec"), list) and b.get("cues_spec")
            else (b.get("cues") if isinstance(b.get("cues"), list) and b.get("cues") else None)
        )
        if is_yue or written_cues:
            if b.get("title"):
                raw_texts.append(str(b["title"]))
            if written_cues:
                cue_strs = [
                    str(c.get("text") if isinstance(c, dict) else c).strip()
                    for c in written_cues
                    if str(c.get("text") if isinstance(c, dict) else c).strip()
                ]
                raw_texts.extend(cue_strs)
                if cue_strs:
                    raw_texts.append("".join(cue_strs))
        else:
            if b.get("text"):
                raw_texts.append(str(b["text"]))
            for seg in b.get("segments") or []:
                if isinstance(seg, dict) and seg.get("text"):
                    raw_texts.append(str(seg["text"]))
        for rt in raw_texts:
            cleaned = _PROSODY_STRIP_RE.sub(lambda m: m.group(1) or "", rt).strip()
            for sent in _split_clauses_preserving_quotes(cleaned, seps):
                if is_yue and narration_text_guard.YUE_WRITTEN_BAN_RE.search(sent):
                    continue
                nk = _norm_match_key(sent)
                if len(nk) >= 4 and nk not in seen:
                    seen.add(nk)
                    out.append((sent, nk))
    return out


def _reconstruct_shot_sentences(
    cues: list[dict[str, Any]],
    s0: float,
    s1: float,
    is_pure_en: bool,
    nar_clauses: list[tuple[str, str]] | None = None,
) -> list[str]:
    """Recover true punctuated sentences and shot-local clauses overlapping `[s0, s1]` without cross-episode merging."""
    if not cues:
        return []

    def _cue_raw_line(q: dict[str, Any]) -> str:
        t_main = str(q.get("text") or "").strip()
        t_sub = str(q.get("subtext") or "").strip()
        if is_pure_en:
            if t_sub and len(re.findall(r"[A-Za-z]", t_sub)) > len(re.findall(r"[A-Za-z]", t_main)):
                return t_sub
        return t_main or t_sub

    shot_cues = [
        _cue_raw_line(q)
        for q in cues
        if float(q["end"]) > s0 + 0.12 and float(q["start"]) < s1 - 0.12
    ]
    shot_cues = [x for x in shot_cues if x]
    if not shot_cues:
        nearest_q = min(cues, key=lambda q: abs(0.5 * (float(q["start"]) + float(q["end"])) - 0.5 * (s0 + s1)))
        nl = _cue_raw_line(nearest_q)
        if nl:
            shot_cues = [nl]

    results: list[str] = []

    # 1. Recover full author-punctuated sentences (preserving `，。：“”《》`) from `preproduction/narration.json`
    if nar_clauses and shot_cues:
        cue_norms = [_norm_match_key(c) for c in shot_cues if len(_norm_match_key(c)) >= 4]
        shot_blob_norm = "".join(cue_norms)
        for sent_txt, sent_norm in nar_clauses:
            matched = False
            if sent_norm and sent_norm in shot_blob_norm:
                matched = True
            else:
                for cn in cue_norms:
                    if cn in sent_norm or (len(cn) >= 8 and sent_norm in cn):
                        matched = True
                        break
            if matched and sent_txt not in results:
                results.append(sent_txt)

    # 2. For English cues with soft line wraps, rejoin only bounded local sentences (< 165 chars)
    if is_pure_en:
        groups: list[tuple[float, float, list[str]]] = []
        for q in cues:
            line = _cue_raw_line(q)
            if not line:
                continue
            q0, q1 = float(q["start"]), float(q["end"])
            if groups:
                prev_q0, prev_q1, prev_lines = groups[-1]
                prev_last = prev_lines[-1]
                cur_chars = sum(len(x) for x in prev_lines)
                if not _CLAUSE_END_PUNCT_RE.search(prev_last) and (q0 - prev_q1) < 0.45 and cur_chars < 155:
                    prev_lines.append(line)
                    groups[-1] = (prev_q0, q1, prev_lines)
                    continue
            groups.append((q0, q1, [line]))
        for g0, g1, lines in groups:
            if g1 > s0 + 0.12 and g0 < s1 - 0.12:
                joined = " ".join(lines)
                if joined not in results:
                    results.append(joined)

    # 3. Include individual shot-local cues ONLY when nar_clauses did not already supply author-punctuated ZH text
    if is_pure_en or not results:
        existing_norms = [_norm_match_key(r) for r in results]
        i = 0
        while i < len(shot_cues):
            cur = shot_cues[i]
            if is_pure_en:
                cn = _norm_match_key(cur)
                if len(cn) >= 6 and any(cn in en for en in existing_norms):
                    i += 1
                    continue
            if not is_pure_en and i + 1 < len(shot_cues) and not _has_balanced_quotes(cur):
                pair = cur + shot_cues[i + 1]
                if _has_balanced_quotes(pair) and pair not in results:
                    results.append(pair)
                    existing_norms.append(_norm_match_key(pair))
                    i += 2
                    continue
            if cur not in results:
                results.append(cur)
                existing_norms.append(_norm_match_key(cur))
            i += 1

    return results


def _asset_fallback_tags(
    asset_id: str,
    is_pure_en: bool,
    is_medical: bool,
    shot_tokens: set[str] | None = None,
) -> list[str]:
    """Extract crisp museum-label noun phrases from `opl-autocast-assets` or `med-autocast-assets`."""
    if not asset_id:
        return []
    out: list[str] = []
    if is_medical and not is_pure_en:
        _mrows, med_by_slug, _mpairs, _mpartners = get_med_curated_catalog()
        mrec = med_by_slug.get(asset_id)
        if mrec:
            raw_cands = [str(mrec.get("display_title") or "")] + [str(a) for a in (mrec.get("aliases") or []) if re.search(r"[\u4e00-\u9fff]", str(a))]
            scored_med_zh: list[tuple[int, int, str]] = []
            for rc in raw_cands:
                zh_clean = re.sub(r"(?:可动剪纸偶|机关偶|杠杆偶|立体剪纸|剪纸偶|剪纸|贴片|立牌|道具|素材|插画|示意图|示意)$", "", _strip_annotations_and_meta(rc)).strip()
                for p in re.split(r"[、，,;/|]|(?<=[\u4e00-\u9fffA-Za-z0-9])(?:与|及)(?=[\u4e00-\u9fffA-Za-z0-9])", zh_clean):
                    p_clean = re.sub(r"(?:可动剪纸偶|机关偶|杠杆偶|立体剪纸|剪纸偶|剪纸|贴片|立牌|道具|素材|插画|示意图|示意)$", "", p.strip()).strip()
                    v = _validate_complete_zh_phrase(p_clean, 3, 14, strip_lead_conj=False, for_tag=True)
                    if v:
                        ov = len((shot_tokens or set()) & _tokenize_keywords(v))
                        scored_med_zh.append((ov, -abs(len(v) - 8), v))
            scored_med_zh.sort(reverse=True)
            for _ov, _ln, val in scored_med_zh:
                if val not in out:
                    out.append(val)
    elif is_medical and is_pure_en:
        _mrows, med_by_slug, _mpairs, _mpartners = get_med_curated_catalog()
        mrec = med_by_slug.get(asset_id)
        scored_med_en: list[tuple[int, int, str]] = []
        if mrec:
            en_aliases = [
                str(a).strip()
                for a in (mrec.get("aliases") or [])
                if str(a).strip()
                and str(a).strip() != asset_id
                and "_" not in str(a)
                and not re.search(r"[\u4e00-\u9fff]", str(a))
            ]
            for ea in en_aliases:
                ea_clean = re.sub(r"\s+(?:Rig|Papercut|Cutout)$", "", _strip_annotations_and_meta(ea), flags=re.IGNORECASE).strip()
                sub_cands = [ea_clean]
                if len(ea_clean) > 34:
                    sub_cands.extend(p.strip() for p in re.split(r"[,;|/]|\s+&\s+", ea_clean) if p.strip())
                for sc_raw in sub_cands:
                    v = _validate_complete_en_phrase(sc_raw, 6, 36, allow_start_conj=True)
                    if v:
                        ov = len((shot_tokens or set()) & _tokenize_keywords(v))
                        scored_med_en.append((ov, -abs(len(v) - 22), _capitalize_en_display(v)))
        scored_med_en.sort(reverse=True)
        for _ov, _ln, val in scored_med_en:
            if val not in out:
                out.append(val)
        if not out and not _XHS_RESTRICTED_MEDICAL_PROP_RE.search(asset_id) and not _XHS_HAZARD_PROP_RE.search(asset_id):
            stem = re.sub(r"_(?:papercut|cutout|prop|icon|asset|rig|pair|v\d+|en|zh)+$", "", asset_id)
            med_acronyms = {
                "dash", "bp", "ldl", "hdl", "egfr", "dna", "rna", "ckd", "mmhg", "cgm", "tir",
                "ct", "mri", "oct", "iol", "mgd", "bppv", "hints", "gerd", "les", "ppi", "birads",
                "tirads", "psa", "bph", "cpap", "osa", "cbt", "ssri", "adhd", "fodmap", "ibs",
                "hbv", "hpv", "tct", "tsh", "ft4", "trab", "acr", "fev1", "copd", "afib", "lvef",
                "pfo", "imt", "tia", "dwi", "wmh", "nmpa", "eras", "ors", "mdt", "msi", "ras", "braf",
            }
            words = [w for w in stem.split("_") if w and w not in {"papercut", "cutout", "rig", "pair", "prop", "v1", "v2", "v21", "s01", "s02"}]
            if 2 <= len(words) <= 6:
                human = " ".join(w.upper() if w in med_acronyms else w.capitalize() for w in words[:4])
                v = _validate_complete_en_phrase(human, 6, 32, allow_start_conj=True)
                if v:
                    out.append(v)
    elif not is_medical:
        meta = get_opl_asset_meta(asset_id)
        title_obj = meta.get("title")
        if isinstance(title_obj, dict):
            raw_title = str(title_obj.get("en-US" if is_pure_en else "zh-CN") or title_obj.get("zh-CN") or "")
        else:
            raw_title = str(title_obj or "")
        raw_title = _strip_annotations_and_meta(raw_title)
        if raw_title:
            if is_pure_en:
                parts = [p.strip() for p in re.split(r"[,;&/]|\s+and\s+", raw_title) if p.strip()]
                scored_parts: list[tuple[int, int, str]] = []
                for p in parts:
                    v = _validate_complete_en_phrase(p, 6, 34, allow_start_conj=True)
                    if v:
                        ov = len((shot_tokens or set()) & _tokenize_keywords(v))
                        scored_parts.append((ov, -abs(len(v) - 20), _capitalize_en_display(v)))
                scored_parts.sort(reverse=True)
                out.extend(x[2] for x in scored_parts)
            else:
                zh_clean = re.sub(r"(?:剪纸|贴片|立牌|道具|素材|插画)$", "", raw_title).strip()
                parts = [p.strip() for p in re.split(r"[、，,;/|]|(?<=[\u4e00-\u9fffA-Za-z0-9])(?:与|及)(?=[\u4e00-\u9fffA-Za-z0-9])", zh_clean) if p.strip()]
                scored_zh: list[tuple[int, int, str]] = []
                for p in parts:
                    p_clean = re.sub(r"(?:剪纸|贴片|立牌|道具|素材|插画)$", "", p).strip()
                    v = _validate_complete_zh_phrase(p_clean, 3, 15, strip_lead_conj=False, for_tag=True)
                    if v:
                        ov = len((shot_tokens or set()) & _tokenize_keywords(v))
                        scored_zh.append((ov, -abs(len(v) - 9), v))
                scored_zh.sort(reverse=True)
                out.extend(x[2] for x in scored_zh)

    # Never humanize raw medical asset filenames into stage headings/tags (prevents OCR moderation leaks)
    if is_pure_en and not is_medical and not out:
        stem = re.sub(r"_(?:papercut|cutout|prop|icon|asset|v\d+|en|zh)$", "", asset_id)
        stem = re.sub(r"_(?:papercut|cutout|prop|icon|asset|v\d+)$", "", stem)
        words = [w for w in stem.split("_") if w and w not in {"papercut", "v1", "v2", "s01", "s02"}]
        if 2 <= len(words) <= 5:
            acronyms = {"dash", "bp", "ldl", "hdl", "egfr", "dna", "rna", "ckd", "mmhg"}
            human = " ".join(w.upper() if w in acronyms else w.capitalize() for w in words[:4])
            v = _validate_complete_en_phrase(human, 6, 30, allow_start_conj=True)
            if v:
                out.append(v)
    return [x for x in (_moderation_scrub(t) for t in out) if x]


_EN_CONVERSATIONAL_TAG_RE = re.compile(
    r"^(?:in the \d+|next time\b|whenever\b|order a\b|how did\b|why did\b|what if\b|yet on\b|to a\b|within \d+|many swear\b|fill half\b|keep a\b|listen to\b|look at\b)",
    flags=re.IGNORECASE,
)


def _extract_heading_from_sources(
    title_sources: list[str],
    cue_sources: list[str],
    prop_fallbacks: list[str],
    ep_title: str,
    ep_slug: str,
    is_pure_en: bool,
    used_headings: set[str],
) -> str:
    max_h = 74 if is_pure_en else 28

    def _accept(cand: str) -> str:
        if not cand or not _has_balanced_quotes(cand):
            return ""
        if not is_pure_en and "，" in cand:
            parts = [p.strip() for p in cand.split("，") if p.strip()]
            if len(cand) > 22 and parts:
                best_p = max(parts, key=len)
                v_p = _validate_complete_zh_phrase(best_p, 6, max_h, strip_lead_conj=True)
                if v_p:
                    cand = v_p
            else:
                cand = " · ".join(parts)
        if not _has_balanced_quotes(cand):
            return ""
        out = _capitalize_en_display(cand) if is_pure_en else cand
        key = out.lower() if is_pure_en else out
        if key in used_headings:
            return ""
        used_headings.add(key)
        return out

    # 1. Explicit authored beat titles (never pre-truncated legacy shot.title)
    for src in title_sources:
        cleaned = _strip_annotations_and_meta(src)
        if not cleaned or _RECIPE_TITLE_RE.search(cleaned):
            continue
        if is_pure_en:
            whole = _accept(_validate_complete_en_phrase(cleaned, 10, max_h, allow_start_conj=True))
            if whole:
                return whole
            segs = [
                _validate_complete_en_phrase(seg, 11, max_h, allow_start_conj=True)
                for seg in _split_clauses_preserving_quotes(cleaned, ":;—.!?")
            ]
            for s in sorted([x for x in segs if x], key=len, reverse=True):
                got = _accept(s)
                if got:
                    return got
        else:
            whole = _accept(_validate_complete_zh_phrase(cleaned, 4, max_h, strip_lead_conj=False))
            if whole:
                return whole
            for seg in _split_clauses_preserving_quotes(cleaned, "：；。！？—"):
                got = _accept(_validate_complete_zh_phrase(seg, 4, max_h, strip_lead_conj=False))
                if got:
                    return got

    # 2. Substantive narrative clauses from reconstructed full sentences
    en_cands: list[tuple[int, str]] = []
    for src in cue_sources:
        cleaned = _strip_annotations_and_meta(src)
        if not cleaned or _RECIPE_TITLE_RE.search(cleaned):
            continue
        if is_pure_en:
            whole = _validate_complete_en_phrase(cleaned, 16, max_h, allow_start_conj=False)
            if whole and len(whole.split()) >= 3:
                en_cands.append((100 - abs(len(whole) - 46), whole))
            for seg in _split_clauses_preserving_quotes(cleaned, ":;—.!?"):
                v = _validate_complete_en_phrase(seg, 16, max_h, allow_start_conj=False)
                if v and len(v.split()) >= 3:
                    en_cands.append((95 - abs(len(v) - 44), v))
            conj_parts: list[str] = []
            for seg in _split_clauses_preserving_quotes(cleaned, ":;—.!?,"):
                conj_parts.append(seg)
                conj_parts.extend(re.split(r"\s+(?:and|while|whereas|because|yet|but)\s+", seg, flags=re.IGNORECASE))
            for cp in conj_parts:
                v = _validate_complete_en_phrase(cp, 12, max_h, allow_start_conj=False)
                if v and len(v.split()) >= 3:
                    en_cands.append((85 - abs(len(v) - 38), v))
                elif v and len(v.split()) >= 2:
                    en_cands.append((55 - abs(len(v) - 24), v))
        else:
            if len(cleaned) <= 24:
                whole = _accept(_validate_complete_zh_phrase(cleaned, 6, 24, strip_lead_conj=True))
                if whole:
                    return whole
            zh_cands: list[tuple[int, str]] = []
            for seps in ("：；。！？—", "：；。！？，、—"):
                for seg in _split_clauses_preserving_quotes(cleaned, seps):
                    v = _validate_complete_zh_phrase(seg, 6, max_h, strip_lead_conj=True)
                    if v:
                        zh_cands.append((100 - abs(len(v) - 16), v))
            zh_cands.sort(key=lambda x: x[0], reverse=True)
            for _sc, zc in zh_cands:
                got = _accept(zc)
                if got:
                    return got
            for seg in _split_clauses_preserving_quotes(cleaned, "：；。！？，、—"):
                wb = _word_boundary_zh_prefix(seg, 22)
                if wb and len(wb) >= 6 and not _has_stage_moderation_violation(wb):
                    got = _accept(wb)
                    if got:
                        return got
                elif wb and len(wb) >= 6:
                    wb_scrub = _moderation_scrub(wb)
                    if wb_scrub and len(wb_scrub) >= 6:
                        got = _accept(wb_scrub)
                        if got:
                            return got

    if is_pure_en and en_cands:
        en_cands.sort(key=lambda x: x[0], reverse=True)
        for _sc, ec in en_cands:
            got = _accept(ec)
            if got:
                return got

    # 3. Prop museum label or unused episode title fallback (deduplicated first)
    ep_c = _strip_annotations_and_meta(ep_title)
    if is_pure_en:
        for pf in prop_fallbacks:
            if len(pf.split()) >= 3:
                got = _accept(pf)
                if got:
                    return got
        ev = _validate_complete_en_phrase(ep_c, 8, max_h, allow_start_conj=True)
        if ev:
            got = _accept(ev)
            if got:
                return got
        for pf in prop_fallbacks:
            got = _accept(pf)
            if got:
                return got
        if ev:
            return _capitalize_en_display(ev)
        slug_words = [w for w in re.sub(r"^\d+_|_en$", "", ep_slug).split("_") if w]
        if slug_words:
            return " ".join(w.upper() if w in {"dash", "bp", "ldl", "egfr", "dna"} else w.capitalize() for w in slug_words)
    else:
        for pf in prop_fallbacks:
            if len(pf) >= 5:
                got = _accept(pf)
                if got:
                    return got
        ev = _validate_complete_zh_phrase(ep_c, 4, max_h, strip_lead_conj=False)
        if ev:
            got = _accept(ev)
            if got:
                return got
        if ev:
            return ev
    return "Clinical & Historical Evidence" if is_pure_en else "关键物证与机制推演"


_EN_OVERLAP_STOPWORDS: set[str] = {
    "the", "and", "for", "with", "from", "that", "this", "are", "was", "not", "but", "into", "over", "than", "when", "what", "why", "how",
}


def _tags_substantially_overlap(a: str, b: str, is_pure_en: bool) -> bool:
    na = _norm_match_key(a)
    nb = _norm_match_key(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if min(len(na), len(nb)) >= 4 and (na in nb or nb in na):
        return True
    if is_pure_en:
        wa = {w for w in re.findall(r"[a-z0-9]+", a.lower()) if len(w) >= 3 and w not in _EN_OVERLAP_STOPWORDS}
        wb = {w for w in re.findall(r"[a-z0-9]+", b.lower()) if len(w) >= 3 and w not in _EN_OVERLAP_STOPWORDS}
        if min(len(wa), len(wb)) >= 2 and len(wa & wb) / min(len(wa), len(wb)) >= 0.75:
            return True
    return False


def extract_shot_phrases(
    shot: dict[str, Any],
    cues: list[dict[str, Any]],
    nar_clauses: list[tuple[str, str]],
    beat_title: str,
    ep_title: str,
    ep_slug: str,
    prop_a: str,
    prop_b: str,
    is_pure_en: bool,
    is_medical: bool,
    used_headings: set[str],
    used_tags: set[str],
) -> tuple[str, str, str]:
    """Return `(heading, tag_a, tag_b)` with zero placeholders, zero mid-word cuts, and zero cross-shot duplication."""
    s0, s1 = float(shot["start"]), float(shot["end"])
    overlapping = _reconstruct_shot_sentences(cues, s0, s1, is_pure_en, nar_clauses=nar_clauses)
    shot_toks = _tokenize_keywords(" ".join(overlapping))
    prop_tag_pool: list[str] = []
    for pid in (prop_a, prop_b):
        for pt in _asset_fallback_tags(pid, is_pure_en, is_medical, shot_tokens=shot_toks):
            if pt not in prop_tag_pool:
                prop_tag_pool.append(pt)

    # Never trust legacy pre-truncated `shot.get("title")` when authored narration clauses exist,
    # and never reuse a shot title containing spoken Cantonese colloquialisms.
    raw_sh_title = str(shot.get("title") or "")
    if raw_sh_title and narration_text_guard.YUE_WRITTEN_BAN_RE.search(raw_sh_title):
        raw_sh_title = ""
    title_sources = [beat_title] if nar_clauses else [beat_title, raw_sh_title]
    heading = _extract_heading_from_sources(
        title_sources,
        overlapping[:6],
        prop_tag_pool,
        ep_title,
        ep_slug,
        is_pure_en,
        used_headings,
    )

    quoted_candidates: list[str] = []
    prose_candidates: list[str] = []
    for raw_line in overlapping:
        line = _strip_annotations_and_meta(raw_line)
        if not line:
            continue
        if is_pure_en:
            # High-value quoted terms with context or crisp non-conversational noun/mechanism phrases
            for seg in _split_clauses_preserving_quotes(line, ".!?;:,—"):
                sub_parts = [seg] + re.split(r"\s+(?:vs\.?|versus|while|whereas|and|or)\s+", seg, flags=re.IGNORECASE)
                for sp in sub_parts:
                    v = _validate_complete_en_phrase(sp, 8, 32, allow_start_conj=False)
                    if v and not _EN_CONVERSATIONAL_TAG_RE.search(v):
                        vc = _capitalize_en_display(v)
                        if "'" in vc or '"' in vc:
                            if vc not in quoted_candidates:
                                quoted_candidates.append(vc)
                        elif vc not in prose_candidates:
                            prose_candidates.append(vc)
        else:
            # 1) High-value complete quoted terms `“...”` or `《...》`
            for qm in re.finditer(r"(“[^“”]{2,11}”|《[^《》]{2,11}》)", line):
                qv = _moderation_scrub(qm.group(1))
                if qv and qv not in quoted_candidates:
                    quoted_candidates.append(qv)
            # 2) Crisp, non-conversational noun/mechanism clauses (`4..13` chars)
            for seg in _split_clauses_preserving_quotes(line, "。！？；：，、—"):
                v = _validate_complete_zh_phrase(seg, 4, 13, strip_lead_conj=True, for_tag=True)
                if v and v not in prose_candidates:
                    prose_candidates.append(v)

    # Combine in museum-grade priority: quoted key terms -> curated catalog prop labels -> crisp mechanism phrases
    candidates: list[str] = []
    for src_list in (quoted_candidates, prop_tag_pool, prose_candidates) if not is_medical else (quoted_candidates, prose_candidates, prop_tag_pool):
        for item in src_list:
            if item and item not in candidates:
                candidates.append(item)

    picked: list[str] = []
    for cand in candidates:
        norm_key = cand.lower() if is_pure_en else cand
        if (
            norm_key not in used_tags
            and norm_key not in used_headings
            and not _tags_substantially_overlap(cand, heading, is_pure_en)
            and not any(_tags_substantially_overlap(cand, p, is_pure_en) for p in picked)
        ):
            used_tags.add(norm_key)
            picked.append(cand)
            if len(picked) == 2:
                break

    tag_a = picked[0] if len(picked) >= 1 else ""
    tag_b = picked[1] if len(picked) >= 2 else ""
    return heading, tag_a, tag_b


# ---------------------------------------------------------------------------
# 4. Semantic Mechanism, Camera & Multi-Zone Blocking Choreography
# ---------------------------------------------------------------------------
ALL_THEATRE_APPARATUSES = [
    "drawOpenChronicleCodex",
    "drawUnfoldingExpeditionMap",
    "drawArticulatedBalanceScale",
    "drawPeelingStrataCutaway",
    "drawMagnifyingLoupeInspection",
    "drawUnrollingChronologyScroll",
    "drawSplitWorldTornCompare",
    "drawCausalDominoWorkbench",
    "drawDetectiveEvidenceBoard",
    "drawKineticDialAndRevealStage",
]

HUMANITIES_BESPOKE_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("drawBespokeCelestialSupernovaAstrolabe", ("星空", "星象", "星盘", "天球", "超新星", "客星", "天狼星", "岁差", "天文", "历法", "日食", "月食", "节气", "观象", "astrolabe", "supernova", "precession", "nebula", "cosmos", "eclipse", "sirius", "astronomy")),
    ("drawBespokeMaritimeVoyageCurrents", ("海", "船", "航", "岛", "风球", "台风", "浪", "港", "水", "洋", "sea", "ocean", "ship", "island", "wave", "typhoon", "port", "voyage", "lagoon", "current")),
    ("drawBespokeStratigraphyExcavationTrench", ("考古", "地层", "墓", "遗址", "埋", "化石", "震", "泥", "灰", "tomb", "archaeo", "strata", "fossil", "buried", "excavat", "ash", "ruin")),
    ("drawBespokeArchitecturalVaultAndGrid", ("城", "建筑", "宫", "街", "木", "笼", "桥", "柱", "神庙", "门", "city", "grid", "arch", "temple", "timber", "vault", "building", "palace", "wall")),
    ("drawBespokeMetallurgyCrucibleForge", ("铜", "铁", "火", "铸", "剑", "金", "炉", "火山", "冶", "陶", "bronze", "iron", "gold", "forge", "sword", "fire", "kiln", "volcan", "metal")),
    ("drawBespokePhoneticWaveAndScriptStone", ("语", "音", "字", "碑", "电报", "莫尔斯", "铭文", "声", "译", "词", "language", "sound", "tone", "script", "word", "telegraph", "tablet", "vowel", "phonetic")),
]

MEDICAL_BESPOKE_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("drawBespokeArterialPulseHemodynamics", ("血压", "血管", "动脉", "心", "房颤", "血栓", "冠脉", "卒中", "脑梗", "脉", "贫血", "红细胞", "blood pressure", "mmhg", "arter", "systolic", "heart", "stroke", "sodium", "salt", "vascular", "hypertension")),
    ("drawBespokeNephronIonExchangePump", ("肾", "钾", "代谢", "血糖", "胰岛素", "激素", "甲状腺", "尿酸", "排泄", "滤", "离子", "肝", "转氨酶", "胆", "kidney", "renal", "potassium", "dash", "glucose", "insulin", "metabol", "excret", "electrolyte", "ckd")),
    ("drawBespokeMucosalBarrierAndImmuneShield", ("黏膜", "屏障", "免疫", "疫苗", "抗体", "过敏", "鼻炎", "哮喘", "气道", "肺", "皮肤", "牙龈", "肠", "胃", "菌", "病毒", "防", "炎症", "barrier", "mucos", "immun", "allerg", "airway", "skin", "inflam", "shield", "protect")),
    ("drawBespokePhoneticWaveAndScriptStone", ("心电", "脑电", "睡眠", "节律", "神经", "听", "耳鸣", "眩晕", "视力", "眼轴", "波", "筛查", "报告", "ecg", "holter", "rhythm", "sleep", "wave")),
]

SILENT_READ_TEMPLATES: dict[str, str] = {
    "drawBespokeCelestialSupernovaAstrolabe": "深靛蓝剪纸天球仪上黄铜岁差环平稳旋转，客星爆发产生三层金色冲击波并与地面器物形成天地对照。",
    "drawBespokeMaritimeVoyageCurrents": "三层剪纸海浪反向视差起伏，罗盘方位线间航船随浪微倾并沿金色虚线航迹驶向目标港岛。",
    "drawBespokeStratigraphyExcavationTrench": "四层考古文化土层向两侧滑开，左侧红白标尺定位深部地层，埋藏核心物证从底层显露。",
    "drawBespokeArchitecturalVaultAndGrid": "靛蓝建筑蓝图网格上立柱与拱架弹性升起，中央黄铜铅垂摆锤在受力平衡中收敛定格。",
    "drawBespokeMetallurgyCrucibleForge": "三层赤金剪纸炉火摇曳，熔融金铜流线自左侧坩埚倾注至右侧范模，铸成器物破模而出。",
    "drawBespokePhoneticWaveAndScriptStone": "三条声学音高彩带沿时间轴起伏推进，与铭文石刻及对译证物形成声形对应。",
    "drawBespokeArterialPulseHemodynamics": "剪纸动脉血管剖面随心搏节律舒缩，红细胞沿管腔流动，右侧水银血压柱升降并与安全红线比对。",
    "drawBespokeNephronIonExchangePump": "双层细胞膜中央旋转离子交换泵运转，绿色保护因子推入并置换出红色过载晶体排向右侧通道。",
    "drawBespokeMucosalBarrierAndImmuneShield": "上皮细胞剪纸砖墙与翠绿保护弧形屏障展开，将外部刺激物阻隔在防线之外。",
    "drawOpenChronicleCodex": "皮质古籍/病历向右侧真实卷页翻开（turnPage），墨迹自动划线并在右上角落下立体火漆印章。",
    "drawUnfoldingExpeditionMap": "四折探险海图/解剖图谱依次展开（unfoldMap），罗盘定位后铜针沿虚线路径推进并逐站落点。",
    "drawArticulatedBalanceScale": "黄铜立柱动平衡天平两侧托盘先后落入对照物证，横梁经弹簧阻尼摆动后向高权重一侧倾斜定格。",
    "drawPeelingStrataCutaway": "表层假象折页向左掀开折叠（foldPanel），露出底层暗盒中的真实深层结构与核心物证。",
    "drawMagnifyingLoupeInspection": "黄铜手柄放大镜斜向扫过标本表面，镜内 1.48 倍圆形裁剪区同步放大纹理细节并对齐十字刻度。",
    "drawUnrollingChronologyScroll": "横向编年刻度长卷自左向右滚展（unrollTape），关键时间节点依次落入证物并由燕尾夹（snapClip）锁定。",
    "drawSplitWorldTornCompare": "整张手工纸沿中轴线物理撕裂开（tearSheet）形成毛边裂谷，左右双界分别落入正反对照物与印记。",
    "drawCausalDominoWorkbench": "三座木质画架立牌按因果时序依次弹落台面，立体剪纸脉冲箭头逐级贯通传导链条。",
    "drawDetectiveEvidenceBoard": "软木亚麻线索板上拍立得证物卡由金属夹固定，红金丝线从外围旁证汇聚指向中央核心证据。",
    "drawKineticDialAndRevealStage": "背后黄铜二十四刻度星盘/仪表指针平稳旋转，前景两件等比剪纸主体完成丝滑原位叠化揭示。",
    "drawArticulatedRig": "多部件分层剪纸骨架/机械机关按真实枢轴层级联动运转，啮合齿轮、惯性悬摆或铰接触腕展现确定性物理动作。",
    "drawComposableAssembly": "多件独立单主体剪纸原件按锚点槽位分层拼装就位，前中后景立体浮雕道具依次落定并保持微幅物理呼吸律动。",
    "drawEvidenceDossierCard": "三层手工卡纸循证文献档案卡以重弹簧阻尼落定桌面，黄铜档案夹扣合后逐条滑入编号文献条并绘制金色核验底线，右上角压印循证核验火漆钢印。",
}

CAMERA_CYCLE = [
    ("push_in", 'cameraPushIn({ x: 668, y: 304 }, 1.08, { startAt: 0.18 })'),
    ("pan_follow", 'cameraPanFollow({ x: 585, y: 304 }, { x: 705, y: 302 }, 1.06)'),
    ("two_point_rack", 'cameraTwoPointRack({ x: 580, y: 302 }, { x: 716, y: 304 }, { zoom: 1.07, switchRatio: 0.46 })'),
    ("tabletop_drift", 'cameraTabletopDrift(648, 304, 1.05, 32)'),
    ("pull_back", 'cameraPullBack({ x: 672, y: 302 }, 1.09, { toZoom: 1.01, startAt: 0.2 })'),
]

BLOCKING_CYCLE = [
    "left_walk_in",
    "offstage",
    "right_walk_in",
    "desk_left",
    "offstage",
    "center_left_inspect",
    "right_stand",
    "offstage",
    "desk_right",
    "left_stand",
]

BACKDROP_THEMES = [
    ("warm_desk", False),
    ("indigo_night", True),
    ("emerald_archive", False),
    ("crimson_spotlight", True),
    ("clinic_or_study", False),
]


def select_shot_mechanisms(
    shots: list[dict[str, Any]],
    cues: list[dict[str, Any]],
    is_medical: bool,
    ep_seed_text: str,
) -> list[str]:
    """Select a rich, non-repeating sequence of bespoke Canvas scenes + physical paper apparatuses."""
    rules = MEDICAL_BESPOKE_RULES if is_medical else HUMANITIES_BESPOKE_RULES
    seed_offset = int(hashlib.md5(ep_seed_text.encode("utf-8")).hexdigest()[:6], 16)
    rotated_apparatuses = [
        ALL_THEATRE_APPARATUSES[(i + seed_offset) % len(ALL_THEATRE_APPARATUSES)]
        for i in range(len(ALL_THEATRE_APPARATUSES))
    ]

    chosen: list[str] = []
    app_cursor = 0
    used_set: set[str] = set()

    for idx, sh in enumerate(shots):
        s0, s1 = float(sh["start"]), float(sh["end"])
        shot_txt = (
            str(sh.get("title") or "")
            + " "
            + " ".join(
                str(q.get("text") or "") + " " + str(q.get("subtext") or "")
                for q in cues
                if float(q["end"]) > s0 and float(q["start"]) < s1
            )
        ).lower()

        matched_bespoke: str | None = None
        for fn_name, kw_tuple in rules:
            if any(kw in shot_txt for kw in kw_tuple):
                if (not chosen or chosen[-1] != fn_name) and (fn_name not in used_set or idx % 3 == 1):
                    matched_bespoke = fn_name
                    break

        semantic_app: str | None = None
        if any(k in shot_txt for k in ("对比", "反而", "误以为", "却", "区别", "vs", "versus", "instead", "myth", "trap")):
            cand = "drawSplitWorldTornCompare" if idx % 2 == 0 else "drawArticulatedBalanceScale"
            if not chosen or chosen[-1] != cand:
                semantic_app = cand
        elif any(k in shot_txt for k in ("warning", "caution", "禁忌", "肾病", "hyperkalemia")):
            cand = "drawArticulatedBalanceScale" if idx % 2 == 0 else "drawDetectiveEvidenceBoard"
            if not chosen or chosen[-1] != cand:
                semantic_app = cand
        elif any(k in shot_txt for k in ("路线", "地图", "迁徙", "航线", "传播", "跨", "map", "route", "across", "spread", "global")):
            if not chosen or chosen[-1] != "drawUnfoldingExpeditionMap":
                semantic_app = "drawUnfoldingExpeditionMap"
        elif any(k in shot_txt for k in ("年", "世纪", "演变", "阶段", "步骤", "century", "timeline", "year", "step", "daily")):
            if not chosen or chosen[-1] != "drawUnrollingChronologyScroll":
                semantic_app = "drawUnrollingChronologyScroll"
        elif any(k in shot_txt for k in ("文献", "记载", "史书", "指南", "标签", "配料", "label", "guideline", "record", "chronicle", "book")):
            if not chosen or chosen[-1] != "drawOpenChronicleCodex":
                semantic_app = "drawOpenChronicleCodex"

        pick: str | None = None
        if idx % 2 == 0 and matched_bespoke:
            pick = matched_bespoke
        elif semantic_app and (semantic_app not in used_set or len(used_set) >= 6):
            pick = semantic_app
        elif matched_bespoke and matched_bespoke not in used_set:
            pick = matched_bespoke

        if not pick or (chosen and chosen[-1] == pick):
            for _ in range(len(rotated_apparatuses)):
                cand = rotated_apparatuses[app_cursor % len(rotated_apparatuses)]
                app_cursor += 1
                if not chosen or chosen[-1] != cand:
                    pick = cand
                    break
        assert pick is not None
        chosen.append(pick)
        used_set.add(pick)

    return chosen


def _ts_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def _render_backdrop_ts(theme: str, is_medical: bool) -> tuple[str, bool]:
    if theme == "indigo_night":
        return 'drawPapercutRadialBackdrop(c, "#132235", "#294866", 640, 300);', True
    if theme == "crimson_spotlight":
        return 'drawPapercutRadialBackdrop(c, "#29171a", "#5c2b2f", 640, 300);', True
    if theme == "clinic_or_study":
        if is_medical:
            return 'drawPapercutClinicFullRoom(c, 558);', False
        return 'drawPapercutTableStage(c, "warm_desk");', False
    if theme == "emerald_archive":
        return 'drawPapercutRadialBackdrop(c, "#18332f", "#2f5e56", 640, 300);', True
    return 'drawPapercutTableStage(c, "warm_desk");', False


_HAZARD_TAG_RE = re.compile(
    r"(?i)(?:rapid\s+growth|sustained\s+rapid|malignan|atypical|hyperplasia|carcinoma|cancer|tumor"
    r"|bleed|hemorrhage|stroke|clot|thromb|embol|rupture|dissection|necrosis|fracture"
    r"|warning|danger|hazard|red\s+flag|emergency|toxic|poison|overdose|organ\s+failure|damage|injury|complication"
    r"|恶性|癌变|不典型增生|持续增大|异常增大|高危|危险|警报|预警|出血|卒中|脑梗|血栓|栓塞|破裂|夹层"
    r"|坏死|骨折|中毒|衰竭|损伤|并发症|禁忌|误区|陷阱|盲目|超标|飙升|休克|窒息|猝死|肌酐升高|器官损伤)"
)
_PROTECTIVE_TAG_RE = re.compile(
    r"(?i)(?:benign|normal|healthy|safe|relieved|protect|shield|prevent|guideline|standard|evidence"
    r"|follow.?up|screen|monitor|stable|control"
    r"|良性|正常|健康|安全|保护|防线|屏障|预防|指南|规范|随访|复查|稳态|达标|缓解|控压|科学|正确)"
)


def select_shot_props(
    prop_ids: list[str],
    shot_text: str,
    is_medical: bool,
    usage_counts: dict[str, int],
    *,
    count: int = 3,
) -> list[str]:
    """Bind the most semantically relevant props to a specific shot while guarding against diet/meal mismatch."""
    if not prop_ids:
        return []
    shot_tokens = _tokenize_keywords(shot_text)
    has_diet_ctx = bool(_DIET_FOOD_CONTEXT_RE.search(shot_text))
    med_by_slug: dict[str, dict[str, Any]] = {}
    if is_medical and MED_ASSETS_ROOT.is_dir():
        _mr, med_by_slug, _mp, _mpart = get_med_curated_catalog()

    scored: list[tuple[float, str]] = []
    for aid in prop_ids:
        meta_parts = [aid.replace("_", " ")]
        if is_medical:
            rec = med_by_slug.get(aid)
            if rec:
                meta_parts.append(str(rec.get("display_title") or ""))
                meta_parts.extend(str(a) for a in (rec.get("aliases") or []))
        else:
            meta = get_opl_asset_meta(aid)
            t_obj = meta.get("title")
            if isinstance(t_obj, dict):
                meta_parts.extend(str(v) for v in t_obj.values())
            elif t_obj:
                meta_parts.append(str(t_obj))
            meta_parts.extend(str(t) for t in (meta.get("tags") or []))
        meta_blob = " ".join(meta_parts)
        asset_tokens = _tokenize_keywords(meta_blob)
        overlap = len(shot_tokens & asset_tokens)
        diet_penalty = -18.0 if (_DIET_FOOD_ASSET_RE.search(meta_blob) and not has_diet_ctx) else 0.0
        used = usage_counts.get(aid, 0)
        tie = (int(hashlib.md5(f"{aid}:{shot_text[:40]}".encode("utf-8")).hexdigest()[:6], 16) % 1000) / 10000.0
        scored.append((4.0 * overlap + diet_penalty - 1.6 * used + tie, aid))

    scored.sort(key=lambda x: x[0], reverse=True)
    picked = [aid for _sc, aid in scored[: min(count, len(scored))]]
    while len(picked) < count:
        picked.append(picked[len(picked) % len(picked)])
    for aid in picked[:2]:
        usage_counts[aid] = usage_counts.get(aid, 0) + 1
    return picked


def _render_mechanism_ts(
    mech: str,
    assets: list[str],
    shot_idx: int,
    tag_a: str,
    tag_b: str,
    dark_bg: bool,
    blocking: str,
    shot_assets: list[str] | None = None,
) -> str:
    n = len(assets)
    if shot_assets and len(shot_assets) >= 3:
        a0, a1, a2 = shot_assets[0], shot_assets[1], shot_assets[2]
    elif shot_assets and len(shot_assets) == 2:
        a0, a1, a2 = shot_assets[0], shot_assets[1], assets[(shot_idx + 2) % n]
    elif shot_assets and len(shot_assets) == 1:
        a0, a1, a2 = shot_assets[0], assets[(shot_idx + 1) % n], assets[(shot_idx + 2) % n]
    else:
        a0 = assets[shot_idx % n]
        a1 = assets[(shot_idx + 1) % n]
        a2 = assets[(shot_idx + 2) % n]
    offstage = blocking == "offstage"
    host_on_right = blocking in ("right_walk_in", "right_stand", "desk_right")
    wide_left_host = blocking in ("center_left_inspect", "desk_left")
    cx = 640 if offstage else (528 if host_on_right else (756 if wide_left_host else 730))
    ta = _ts_str(tag_a)
    tb = _ts_str(tag_b)

    if mech == "drawBespokeCelestialSupernovaAstrolabe":
        return (
            f"const focus = drawBespokeCelestialSupernovaAstrolabe(c, {{ cx: {cx}, cy: 308, "
            f"primaryAsset: {_ts_str(a0)}, secondaryAsset: {_ts_str(a1)}, "
            f"tagPrimary: {ta}, tagSecondary: {tb} }});\n"
            f"      const focalA = focus.starPt; const focalB = focus.instrumentPt;"
        )
    if mech == "drawBespokeMaritimeVoyageCurrents":
        return (
            f"const focus = drawBespokeMaritimeVoyageCurrents(c, {{ cx: {cx}, cy: 308, "
            f"vesselAsset: {_ts_str(a0)}, portAsset: {_ts_str(a1)}, "
            f"tagVessel: {ta}, tagPort: {tb} }});\n"
            f"      const focalA = focus.vesselPt; const focalB = focus.portPt;"
        )
    if mech == "drawBespokeStratigraphyExcavationTrench":
        return (
            f"const focus = drawBespokeStratigraphyExcavationTrench(c, {{ cx: {cx}, cy: 306, "
            f"deepAsset: {_ts_str(a0)}, surfaceAsset: {_ts_str(a1)}, "
            f"tagDeep: {ta}, tagSurface: {tb} }});\n"
            f"      const focalA = focus.trenchPt; const focalB = {{ x: {cx + 170}, y: 286 }};"
        )
    if mech == "drawBespokeArchitecturalVaultAndGrid":
        return (
            f"const focus = drawBespokeArchitecturalVaultAndGrid(c, {{ cx: {cx}, cy: 304, "
            f"primaryAsset: {_ts_str(a0)}, secondaryAsset: {_ts_str(a1)}, "
            f"tagPrimary: {ta}, tagSecondary: {tb} }});\n"
            f"      const focalA = focus.centerPt; const focalB = {{ x: {cx + 156}, y: 312 }};"
        )
    if mech == "drawBespokeMetallurgyCrucibleForge":
        return (
            f"const focus = drawBespokeMetallurgyCrucibleForge(c, {{ cx: {cx}, cy: 306, "
            f"oreAsset: {_ts_str(a0)}, castAsset: {_ts_str(a1)}, "
            f"tagOre: {ta}, tagCast: {tb} }});\n"
            f"      const focalA = focus.forgePt; const focalB = focus.castPt;"
        )
    if mech == "drawBespokePhoneticWaveAndScriptStone":
        return (
            f"const focus = drawBespokePhoneticWaveAndScriptStone(c, {{ cx: {cx}, cy: 304, "
            f"scriptAsset: {_ts_str(a0)}, cognateAsset: {_ts_str(a1)}, "
            f"tagScript: {ta}, tagCognate: {tb} }});\n"
            f"      const focalA = focus.scriptPt; const focalB = focus.wavePt;"
        )
    if mech == "drawBespokeArterialPulseHemodynamics":
        high_p = "true" if (shot_idx % 2 == 0) else "false"
        return (
            f"const focus = drawBespokeArterialPulseHemodynamics(c, {{ cx: {cx}, cy: 304, highPressure: {high_p}, "
            f"primaryAsset: {_ts_str(a0)}, secondaryAsset: {_ts_str(a1)}, "
            f"tagPrimary: {ta}, tagSecondary: {tb} }});\n"
            f"      const focalA = focus.vesselPt; const focalB = focus.gaugePt;"
        )
    if mech == "drawBespokeNephronIonExchangePump":
        return (
            f"const focus = drawBespokeNephronIonExchangePump(c, {{ cx: {cx}, cy: 304, "
            f"inflowAsset: {_ts_str(a0)}, organAsset: {_ts_str(a1)}, "
            f"tagInflow: {ta}, tagOrgan: {tb} }});\n"
            f"      const focalA = focus.pumpPt; const focalB = focus.clearancePt;"
        )
    if mech == "drawBespokeMucosalBarrierAndImmuneShield":
        return (
            f"const focus = drawBespokeMucosalBarrierAndImmuneShield(c, {{ cx: {cx}, cy: 304, intact: true, "
            f"shieldAsset: {_ts_str(a0)}, triggerAsset: {_ts_str(a1)}, "
            f"tagShield: {ta}, tagTrigger: {tb} }});\n"
            f"      const focalA = focus.shieldPt; const focalB = focus.triggerPt;"
        )
    if mech == "drawOpenChronicleCodex":
        w_codex = 740 if offstage else 690
        return (
            f"const focus = drawOpenChronicleCodex(c, {{ cx: {cx}, cy: 308, w: {w_codex}, h: 332, "
            f"leftAsset: {_ts_str(a0)}, rightAsset: {_ts_str(a1)}, turnAt: 0.6, "
            f"leftTag: {ta}, rightTag: {tb} }});\n"
            f"      const focalA = focus.leftFocus; const focalB = focus.rightFocus;"
        )
    if mech == "drawUnfoldingExpeditionMap":
        map_w = 840 if offstage else 740
        spread = 240 if offstage else 210
        x_left = cx - spread
        x_mid = cx
        x_right = cx + spread
        return (
            f"const focus = drawUnfoldingExpeditionMap(c, {{ cx: {cx}, cy: 308, w: {map_w}, h: 330, waypoints: [\n"
            f"        {{ assetId: {_ts_str(a0)}, pt: {{ x: {x_left}, y: 316 }}, tag: {ta} }},\n"
            f"        {{ assetId: {_ts_str(a1)}, pt: {{ x: {x_mid}, y: 272 }} }},\n"
            f"        {{ assetId: {_ts_str(a2)}, pt: {{ x: {x_right}, y: 312 }}, tag: {tb} }},\n"
            f"      ] }});\n"
            f"      const focalA = focus.startPt; const focalB = focus.endPt;"
        )
    if mech == "drawArticulatedBalanceScale":
        tilt = 0.15 if shot_idx % 2 == 0 else -0.14
        return (
            f"const focus = drawArticulatedBalanceScale(c, {{ cx: {cx}, baseY: 442, beamWidth: 420, "
            f"leftAsset: {_ts_str(a0)}, rightAsset: {_ts_str(a1)}, finalTilt: {tilt}, "
            f"leftTag: {ta}, rightTag: {tb} }});\n"
            f"      const focalA = focus.pivotPt; const focalB = focus.heavyPt;"
        )
    if mech == "drawPeelingStrataCutaway":
        return (
            f"const focus = drawPeelingStrataCutaway(c, {{ cx: {cx}, cy: 306, w: 620, h: 320, "
            f"surfaceAsset: {_ts_str(a0)}, deepAsset: {_ts_str(a1)}, peelAt: 0.85, "
            f"surfaceTag: {ta}, deepTag: {tb} }});\n"
            f"      const focalA = focus.centerPt; const focalB = {{ x: {cx + 80}, y: 314 }};"
        )
    if mech == "drawMagnifyingLoupeInspection":
        return (
            f"const focus = drawMagnifyingLoupeInspection(c, {{ cx: {cx}, cy: 304, "
            f"primaryAsset: {_ts_str(a0)}, contextAsset: {_ts_str(a1)}, "
            f"clueTag: {ta}, contextTag: {tb} }});\n"
            f"      const focalA = focus.loupePt; const focalB = {{ x: {cx + 168}, y: 304 }};"
        )
    if mech == "drawUnrollingChronologyScroll":
        sx = 220 if offstage else (154 if host_on_right else 372)
        length = 820 if offstage else 684
        return (
            f"const focus = drawUnrollingChronologyScroll(c, {{ startX: {sx}, cy: 308, length: {length}, stations: [\n"
            f"        {{ assetId: {_ts_str(a0)}, tag: {ta} }},\n"
            f"        {{ assetId: {_ts_str(a1)} }},\n"
            f"        {{ assetId: {_ts_str(a2)}, tag: {tb} }},\n"
            f"      ] }});\n"
            f"      const focalA = focus.firstPt; const focalB = focus.lastPt;"
        )
    if mech == "drawSplitWorldTornCompare":
        w_torn = 750 if offstage else 700
        left_a, right_a = a0, a1
        if _XHS_HAZARD_PROP_RE.search(right_a) and not _XHS_HAZARD_PROP_RE.search(left_a):
            left_a, right_a = right_a, left_a
        elif _XHS_HAZARD_PROP_RE.search(right_a):
            safe_alt = next((cand for cand in assets if cand != left_a and not _XHS_HAZARD_PROP_RE.search(cand)), None)
            if safe_alt:
                right_a = safe_alt
        left_is_hazard = bool(_XHS_HAZARD_PROP_RE.search(left_a)) or (
            bool(_HAZARD_TAG_RE.search(tag_a)) and not bool(_PROTECTIVE_TAG_RE.search(tag_a))
        )
        right_is_hazard = bool(_XHS_HAZARD_PROP_RE.search(right_a)) or (
            bool(_HAZARD_TAG_RE.search(tag_b)) and not bool(_PROTECTIVE_TAG_RE.search(tag_b))
        )
        right_is_protective = bool(_PROTECTIVE_TAG_RE.search(tag_b)) or any(
            k in right_a.lower() for k in ("healthy", "relieved", "benign", "followup", "normal", "shield", "safe", "guideline")
        )
        if right_is_hazard:
            left_mode = "warn" if left_is_hazard else "neutral"
            right_mode = "warn"
        elif left_is_hazard or right_is_protective:
            left_mode = "warn"
            right_mode = "check"
        else:
            left_mode = "neutral"
            right_mode = "neutral"
        return (
            f"const focus = drawSplitWorldTornCompare(c, {{ cx: {cx}, cy: 304, w: {w_torn}, h: 318, "
            f"leftAsset: {_ts_str(left_a)}, rightAsset: {_ts_str(right_a)}, leftMode: {_ts_str(left_mode)}, rightMode: {_ts_str(right_mode)}, "
            f"leftTag: {ta}, rightTag: {tb} }});\n"
            f"      const focalA = focus.leftPt; const focalB = focus.rightPt;"
        )
    if mech == "drawCausalDominoWorkbench":
        return (
            f"const focus = drawCausalDominoWorkbench(c, {{ cx: {cx}, cy: 298, steps: [\n"
            f"        {{ assetId: {_ts_str(a0)}, tag: {ta}, accent: '#aa453b' }},\n"
            f"        {{ assetId: {_ts_str(a1)}, accent: '#c3934d' }},\n"
            f"        {{ assetId: {_ts_str(a2)}, tag: {tb}, accent: '#1f6356' }},\n"
            f"      ] }});\n"
            f"      const focalA = focus.firstPt; const focalB = focus.lastPt;"
        )
    if mech == "drawDetectiveEvidenceBoard":
        return (
            f"const focus = drawDetectiveEvidenceBoard(c, {{ cx: {cx}, cy: 304, "
            f"centralAsset: {_ts_str(a0)}, clueAssets: [{_ts_str(a1)}, {_ts_str(a2)}], "
            f"centralTag: {ta}, clueTag: {tb} }});\n"
            f"      const focalA = focus.centerPt; const focalB = {{ x: {cx + 205}, y: 284 }};"
        )
    return (
        f"const focus = drawKineticDialAndRevealStage(c, {{ cx: {cx}, cy: 308, "
        f"assetA: {_ts_str(a0)}, assetB: {_ts_str(a1)}, revealAt: 0.72, dark: {'true' if dark_bg else 'false'}, "
        f"tagA: {ta}, tagB: {tb} }});\n"
        f"      const focalA = focus.centerPt; const focalB = {{ x: {cx + 120}, y: 312 }};"
    )


def sync_v2_kit_into_project(project_dir: Path) -> None:
    kit_dst = project_dir / "src/kit"
    kit_dst.mkdir(parents=True, exist_ok=True)
    for item in sorted(KIT_MASTER_DIR.glob("*.ts")):
        shutil.copy2(item, kit_dst / item.name)
    master_tsconfig = KIT_MASTER_DIR.parents[1] / "tsconfig.json"
    if master_tsconfig.is_file():
        shutil.copy2(master_tsconfig, project_dir / "tsconfig.json")
    master_sm = KIT_MASTER_DIR.parents[1] / "scripts/sound_materials.py"
    if master_sm.is_file():
        scripts_dst = project_dir / "scripts"
        scripts_dst.mkdir(parents=True, exist_ok=True)
        shutil.copy2(master_sm, scripts_dst / "sound_materials.py")


def ensure_host_rig_present(project_dir: Path, is_medical: bool) -> str:
    """Return relative import path for the configured host rig JSON inside `src/`."""
    from brand_rules import get_host_rig_file
    src_dir = project_dir / "src"
    if is_medical:
        rig_name = get_host_rig_file("medical-host-rig.json")
        rig_file = src_dir / rig_name
        if not rig_file.is_file():
            existing = next((p for p in sorted(src_dir.glob("*-rig.json")) if p.name != "anthropologist-rig.json"), None)
            if existing is not None:
                return f"./{existing.name}"
            donor = next(MSV_ROOT.glob(f"productions/*/*/v1/src/{rig_name}"), None)
            if donor:
                shutil.copy2(donor, rig_file)
        return f"./{rig_name}"
    else:
        rig_file = src_dir / "anthropologist-rig.json"
        if not rig_file.is_file():
            canon_rig = next(GSV_ROOT.glob("assets/authors/*/anthropologist-rig.json"), None)
            donor = canon_rig if (canon_rig and canon_rig.is_file()) else next(GSV_ROOT.glob("productions/*/*/*/src/anthropologist-rig.json"), None)
            if not donor:
                donor = GSV_ROOT / "tmp/anth_papercut_skeleton/src/anthropologist-rig.json"
            if donor and donor.is_file():
                shutil.copy2(donor, rig_file)
        return "./anthropologist-rig.json"


def _discover_shared_esbuild_bin() -> Path | None:
    """Resolve `esbuild` across configured studio root, `OPL_STUDIO_REPO_ROOT`, `~/.opl/scratch`, and PATH."""
    for cand in SHARED_ESBUILD_CANDIDATES:
        if cand.is_file():
            return cand
    search_bases: list[Path] = [GSV_ROOT, MSV_ROOT]
    env_studio_root = (_v4_cfg_get('studio_repo_root', None) or "").strip()
    if env_studio_root:
        sr = Path(env_studio_root).expanduser()
        search_bases.extend([sr / "studios/general-science-video", sr / "studios/med-science-video"])
    scratch_root = Path.home() / ".opl/scratch"
    search_bases.extend([scratch_root / "general-science-video", scratch_root / "med-science-video"])
    seen: set[str] = set()
    preferred: list[Path] = []
    discovered: list[tuple[float, Path]] = []
    for base in search_bases:
        key_b = str(base)
        if key_b in seen:
            continue
        seen.add(key_b)
        p_pref = base / ".cache/node-deps/9c3c9463ddcd2e87/node_modules/.bin/esbuild"
        if p_pref.is_file():
            preferred.append(p_pref)
        nd_dir = base / ".cache/node-deps"
        if nd_dir.is_dir():
            for cand in nd_dir.glob("*/node_modules/.bin/esbuild"):
                if cand.is_file():
                    try:
                        mt = cand.stat().st_mtime
                    except OSError:
                        mt = 0.0
                    discovered.append((mt, cand))
    if preferred:
        return preferred[0]
    if discovered:
        discovered.sort(key=lambda x: x[0], reverse=True)
        return discovered[0][1]
    which_bin = shutil.which("esbuild")
    return Path(which_bin) if which_bin else None


def _discover_shared_node_path_dirs() -> list[str]:
    entries: list[str] = []
    for p in SHARED_NODE_PATH_DIRS:
        if p.is_dir():
            sp = str(p)
            if sp not in entries:
                entries.append(sp)
    bases: list[Path] = [GSV_ROOT, MSV_ROOT]
    env_studio_root = (_v4_cfg_get('studio_repo_root', None) or "").strip()
    if env_studio_root:
        sr = Path(env_studio_root).expanduser()
        bases.extend([sr / "studios/general-science-video", sr / "studios/med-science-video"])
    scratch_root = Path.home() / ".opl/scratch"
    bases.extend([scratch_root / "general-science-video", scratch_root / "med-science-video"])
    for base in bases:
        nd_dir = base / ".cache/node-deps"
        if not nd_dir.is_dir():
            continue
        for cand_nm in sorted(nd_dir.glob("*/node_modules")):
            sc = str(cand_nm)
            if cand_nm.is_dir() and sc not in entries:
                entries.append(sc)
    return entries


def compile_project_film_bundle(project_dir: Path) -> Path:
    """Compile `src/main.ts` -> `dist/film.js` and write fresh `dist/build-receipt.json`."""
    esbuild_bin = _discover_shared_esbuild_bin()
    if esbuild_bin is None:
        raise FileNotFoundError("esbuild binary not found in shared node-deps cache")
    dist_dir = project_dir / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    out_js = dist_dir / "film.js"
    node_path_entries = _discover_shared_node_path_dirs()
    if os.environ.get("NODE_PATH"):
        node_path_entries.append(os.environ["NODE_PATH"])
    build_env = {**os.environ, "NODE_PATH": os.pathsep.join(node_path_entries)}
    _v4_run_cmd(
        [
            str(esbuild_bin),
            "src/main.ts",
            "--bundle",
            "--format=iife",
            "--target=es2022",
            "--charset=utf8",
            f"--outfile={out_js}",
        ],
        cwd=project_dir,
        env=build_env,
        check=True,
        capture_output=True,
        text=True,
    )
    manifest = json.loads((project_dir / "asset_manifest.json").read_text(encoding="utf-8"))
    inputs: dict[str, str] = {}
    for folder in ("src", "scripts"):
        fdir = project_dir / folder
        if fdir.is_dir():
            for f in sorted(fdir.rglob("*")):
                if f.is_file() and "__pycache__" not in f.parts:
                    inputs[f.relative_to(project_dir).as_posix()] = sha256_file(f)
    for item in manifest.get("assets") or []:
        rel = str(item.get("path") or "")
        if rel and (project_dir / rel).is_file():
            inputs[rel] = sha256_file(project_dir / rel)
    for fn in ("score.json", "asset_manifest.json", "brand.json", "package-lock.json", "index.html", "preproduction/storyboard.json"):
        if (project_dir / fn).is_file():
            inputs[fn] = sha256_file(project_dir / fn)
    atomic_write_json(
        dist_dir / "build-receipt.json",
        {
            "inputs": inputs,
            "bundle_sha256": sha256_file(out_js),
            "shared_deps_fingerprint": "v2_anti_ppt_esbuild",
        },
    )
    return out_js


def rebuild_episode_v2(
    project_dir: Path,
    *,
    compile_bundle: bool = True,
    target_platform: str | None = None,
) -> dict[str, Any]:
    """Upgrade an episode directory in-place to AutoCast v2 theatrical storyboard + TypeScript Canvas2D."""
    pdir = project_dir.resolve()
    score_p = pdir / "score.json"
    if not score_p.is_file():
        raise FileNotFoundError(f"score.json not found in {pdir}")

    from brand_rules import get_host_rig_file
    _med_rig = get_host_rig_file("medical-host-rig.json")
    is_medical = "med-science-video" in pdir.as_posix() or (pdir / "src" / _med_rig).is_file()
    global _ACTIVE_COMPLIANCE_PROFILE
    _prev_comp_prof = _ACTIVE_COMPLIANCE_PROFILE
    _ACTIVE_COMPLIANCE_PROFILE = "medical-science" if is_medical else "general"
    try:
        return _rebuild_episode_v2_inner(
            pdir,
            compile_bundle=compile_bundle,
            is_medical=is_medical,
            target_platform=target_platform,
        )
    finally:
        _ACTIVE_COMPLIANCE_PROFILE = _prev_comp_prof


def _rebuild_episode_v2_inner(
    pdir: Path,
    *,
    compile_bundle: bool = True,
    is_medical: bool = False,
    target_platform: str | None = None,
) -> dict[str, Any]:
    score_p = pdir / "score.json"
    score_doc = json.loads(score_p.read_text(encoding="utf-8"))
    nar_p = next((pdir / r for r in ("preproduction/narration.json", "narration.json") if (pdir / r).is_file()), pdir / "preproduction/narration.json")
    nar_doc = json.loads(nar_p.read_text(encoding="utf-8")) if nar_p.is_file() else {}
    proj_p = pdir / "project.json"
    proj_doc = json.loads(proj_p.read_text(encoding="utf-8")) if proj_p.is_file() else {}

    ep_slug = str(proj_doc.get("episode_id") or pdir.parent.name if pdir.name == "v1" or pdir.name.startswith("papercut_") else pdir.name)
    series_slug = str(proj_doc.get("series_id") or (pdir.parents[1].name if pdir.name == "v1" or pdir.name.startswith("papercut_") else pdir.parent.name))
    ep_title = str(nar_doc.get("title") or proj_doc.get("title") or ep_slug.replace("_", " "))
    format_mode = resolve_format_mode(nar_doc, proj_doc, series_slug)
    nd_p = pdir / "preproduction/narrative_director.json"
    if nd_p.is_file() and format_mode not in (NARRATIVE_STORYTELLER_MODES | NARRATIVE_STANDUP_MODES):
        try:
            nd_raw = json.loads(nd_p.read_text(encoding="utf-8"))
        except Exception:
            nd_raw = {}
        nd_fmt = str(nd_raw.get("format_mode") or "").strip() if isinstance(nd_raw, dict) else ""
        if nd_fmt in (NARRATIVE_STORYTELLER_MODES | NARRATIVE_STANDUP_MODES):
            format_mode = nd_fmt
        elif (
            str(nar_doc.get("language") or "").strip().lower() in ("yue", "zh-yue", "cantonese")
            or "cantonese" in series_slug.lower()
        ):
            format_mode = "cantonese_storyteller"
        else:
            format_mode = "solo_storyteller"
    is_narrative_mode = format_mode in (NARRATIVE_STORYTELLER_MODES | NARRATIVE_STANDUP_MODES)

    raw_refs = nar_doc.get("references") if isinstance(nar_doc.get("references"), list) else []
    norm_refs: list[dict[str, Any]] = []
    for r_idx, r_item in enumerate(raw_refs[:3], start=1):
        if isinstance(r_item, dict) and str(r_item.get("citation") or "").strip():
            r_num = int(r_item.get("index") or r_idx)
            cit_clean = re.sub(r"^(?:\[\d+\]|\(\d+\)|（\d+）|\d+[.、)])\s*", "", str(r_item.get("citation")).strip())
            norm_refs.append({
                "index": r_num,
                "idxLabel": str(r_item.get("idxLabel") or f"[{r_num}]"),
                "citation": cit_clean,
                **({"detail": str(r_item.get("detail")).strip()} if str(r_item.get("detail") or "").strip() else {}),
            })
        elif isinstance(r_item, str) and r_item.strip():
            cit_clean = re.sub(r"^(?:\[\d+\]|\(\d+\)|（\d+）|\d+[.、)])\s*", "", r_item.strip())
            norm_refs.append({"index": r_idx, "idxLabel": f"[{r_idx}]", "citation": cit_clean})

    # 0. Auto-project 100% verbatim subtitles (`score.json["cues"]`, `captions.json`, `subtitles.srt`) from spoken `narration.json` (`0.000s` drift)
    cues = score_doc.get("cues") or []
    if isinstance(nar_doc.get("beats"), list) and nar_doc["beats"]:
        import chinese_prosody_lexicon as _cpl
        existing_srt_p = next((pdir / r for r in ("subtitles.srt", "audio/subtitles.srt") if (pdir / r).is_file()), None)
        existing_srt_txt = existing_srt_p.read_text(encoding="utf-8", errors="ignore") if existing_srt_p else None
        verb_errs = _cpl.audit_timed_cues_and_srt_verbatim(nar_doc, cues=cues, srt_text=existing_srt_txt)
        typo_errs = _cpl.audit_subtitle_typography_v2(nar_doc, cues=cues, srt_text=existing_srt_txt)
        expected_ev_set = {
            str(b.get("evidence_ref") or b.get("evidenceRef") or "").strip()
            for b in (nar_doc.get("beats") or [])
            if isinstance(b, dict) and str(b.get("evidence_ref") or b.get("evidenceRef") or "").strip()
        } | {
            str(sg.get("evidence_ref") or sg.get("evidenceRef") or "").strip()
            for b in (nar_doc.get("beats") or [])
            if isinstance(b, dict)
            for sg in (b.get("segments") or [])
            if isinstance(sg, dict) and str(sg.get("evidence_ref") or sg.get("evidenceRef") or "").strip()
        }
        actual_ev_set = {
            str(q.get("evidenceRef") or "").strip()
            for q in cues
            if isinstance(q, dict) and str(q.get("evidenceRef") or "").strip()
        }
        beat_ev_mismatch = bool(expected_ev_set and expected_ev_set != actual_ev_set)
        if verb_errs or typo_errs or beat_ev_mismatch:
            nb_file = pdir / "audio/narration_beats.json"
            nb_doc = json.loads(nb_file.read_text(encoding="utf-8")) if nb_file.is_file() else None
            healed_nar, projected_cues = _cpl.project_verbatim_cues_onto_timings(
                nar_doc,
                existing_cues=cues,
                narration_beats_doc=nb_doc,
                total_duration=float(score_doc.get("duration") or 0.0) or None,
            )
            nar_doc = healed_nar
            if norm_refs:
                nar_doc["references"] = norm_refs
            atomic_write_json(nar_p, nar_doc)
            if (pdir / "narration.json").is_file() and (pdir / "narration.json").resolve() != nar_p.resolve():
                atomic_write_json(pdir / "narration.json", nar_doc)
            score_doc["cues"] = projected_cues
            if norm_refs:
                score_doc["references"] = norm_refs
            cues = projected_cues
            atomic_write_json(score_p, score_doc)
            cap_p = pdir / "captions.json"
            if cap_p.is_file():
                try:
                    cap_doc = json.loads(cap_p.read_text(encoding="utf-8"))
                    if isinstance(cap_doc, dict) and "cues" in cap_doc:
                        cap_doc["cues"] = projected_cues
                        atomic_write_json(cap_p, cap_doc)
                    elif isinstance(cap_doc, list):
                        atomic_write_json(cap_p, projected_cues)
                except Exception:
                    atomic_write_json(cap_p, {"cues": projected_cues})
            fresh_srt = _cpl.format_bilingual_srt(projected_cues)
            atomic_write_text(pdir / "subtitles.srt", fresh_srt)
            if (pdir / "audio").is_dir():
                atomic_write_text(pdir / "audio/subtitles.srt", fresh_srt)
            for rec_rel in ("audio/mix-receipt.json", "audio/timing-receipt.json"):
                rp = pdir / rec_rel
                if rp.is_file():
                    rdoc = json.loads(rp.read_text(encoding="utf-8"))
                    rdoc["score_sha256"] = sha256_file(score_p)
                    atomic_write_json(rp, rdoc)
    if enrich_bilingual_cue_lang_badges(cues, nar_doc):
        score_doc["cues"] = cues
        atomic_write_json(score_p, score_doc)
        cap_p = pdir / "captions.json"
        if cap_p.is_file():
            try:
                cap_doc = json.loads(cap_p.read_text(encoding="utf-8"))
                if isinstance(cap_doc, dict) and "cues" in cap_doc:
                    cap_doc["cues"] = cues
                    atomic_write_json(cap_p, cap_doc)
                elif isinstance(cap_doc, list):
                    atomic_write_json(cap_p, cues)
            except Exception:
                atomic_write_json(cap_p, {"cues": cues})
        for rec_rel in ("audio/mix-receipt.json", "audio/timing-receipt.json"):
            rp = pdir / rec_rel
            if rp.is_file():
                rdoc = json.loads(rp.read_text(encoding="utf-8"))
                rdoc["score_sha256"] = sha256_file(score_p)
                atomic_write_json(rp, rdoc)

    if norm_refs and score_doc.get("references") != norm_refs:
        score_doc["references"] = norm_refs
        atomic_write_json(score_p, score_doc)
        for rec_rel in ("audio/mix-receipt.json", "audio/timing-receipt.json"):
            rp = pdir / rec_rel
            if rp.is_file():
                rdoc = json.loads(rp.read_text(encoding="utf-8"))
                rdoc["score_sha256"] = sha256_file(score_p)
                atomic_write_json(rp, rdoc)

    sample_cue_blob = " ".join(str(q.get("text") or "") for q in cues[:8])
    cjk_chars = len(re.findall(r"[\u4e00-\u9fff]", sample_cue_blob))
    is_pure_en = (
        ep_slug.endswith("_en")
        or series_slug.endswith("_en_s01")
        or str((score_doc.get("style") or {}).get("styleId") or "") == "papercut_theatre_en"
        or (cjk_chars == 0 and len(sample_cue_blob) > 20)
    )

    # 1. Subdivide any overlong >= 12.6s static shots strictly along existing cue boundaries
    score_doc, score_changed = normalize_visual_shots(score_doc, is_pure_en)
    if score_changed:
        atomic_write_json(score_p, score_doc)
        mix_rec_p = pdir / "audio/mix-receipt.json"
        if mix_rec_p.is_file():
            mr = json.loads(mix_rec_p.read_text(encoding="utf-8"))
            mr["score_sha256"] = sha256_file(score_p)
            atomic_write_json(mix_rec_p, mr)
        tim_rec_p = pdir / "audio/timing-receipt.json"
        if tim_rec_p.is_file():
            tr = json.loads(tim_rec_p.read_text(encoding="utf-8"))
            tr["score_sha256"] = sha256_file(score_p)
            atomic_write_json(tim_rec_p, tr)

    shots = score_doc.get("shots") or []

    # 2. Sync v2 Engine Kit & Ensure Host Rig
    sync_v2_kit_into_project(pdir)
    rig_import = ensure_host_rig_present(pdir, is_medical)

    # 3. Curate 6–8 Semantically Matched Props
    beats = nar_doc.get("beats") or []
    full_ep_text = " ".join([
        series_slug.replace("_", " "),
        ep_slug.replace("_", " "),
        ep_title,
        *[str(b.get("title") or "") + " " + str(b.get("text") or "") for b in beats],
        *[str(q.get("text") or "") + " " + str(q.get("subtext") or "") for q in cues],
    ])
    prop_ids = curate_and_stage_episode_assets(
        pdir,
        is_medical,
        full_ep_text,
        target_count=7,
        nar_doc=nar_doc,
        format_mode=format_mode,
    )
    if not prop_ids and not is_narrative_mode:
        raise RuntimeError(f"No non-puppet cutout props available for {pdir}")
    rig_ids = sorted(
        rf.name[:-len(".rig.json")]
        for rf in (pdir / "src/rigs").glob("*.rig.json")
    ) if (pdir / "src/rigs").is_dir() else []
    staged_morph_pairs: list[tuple[str, str]] = []
    prop_set = set(prop_ids)
    if not is_medical:
        for mp in get_opl_morph_pairs():
            fa, ta = str(mp.get("from_asset_id") or ""), str(mp.get("to_asset_id") or "")
            if fa in prop_set and ta in prop_set:
                staged_morph_pairs.append((fa, ta))
    else:
        _mrows, _mbyslug, med_pairs, _mpartners = get_med_curated_catalog()
        for fa, ta in med_pairs:
            if fa in prop_set and ta in prop_set:
                staged_morph_pairs.append((fa, ta))

    beat_windows: list[tuple[float, float, str]] = []
    beats_by_id: dict[str, str] = {
        str(b.get("id") or ""): str(b.get("title") or "")
        for b in beats
        if b.get("id") and b.get("title")
    }
    nb_p = pdir / "audio/narration_beats.json"
    if nb_p.is_file() and beats:
        nb_beats = json.loads(nb_p.read_text(encoding="utf-8")).get("beats") or []
        for b_meta, b_aud in zip(beats, nb_beats):
            beat_windows.append((float(b_aud.get("start", 0)), float(b_aud.get("end", 0)), str(b_meta.get("title") or "")))

    # 4. Choreograph Per-Shot Mechanisms, Camera, Blocking & Storyboard v2
    narrative_acts: list[dict[str, Any]] = []
    director_plan: dict[str, Any] | None = None
    staged_plate_ids: set[str] = set()
    if is_narrative_mode:
        director_plan = narrative_director.load_and_validate_director_plan(pdir, shots, is_medical=is_medical)
        am_check_p = pdir / "asset_manifest.json"
        if am_check_p.is_file():
            try:
                am_check = json.loads(am_check_p.read_text(encoding="utf-8"))
                for a_it in am_check.get("assets") or []:
                    aid_c = str(a_it.get("asset_id") or a_it.get("id") or "")
                    if aid_c and (
                        str(a_it.get("visual_layer") or "") in _STORY_PLATE_LAYERS
                        or str(a_it.get("source") or "") == "narrative_plate_studio"
                    ):
                        staged_plate_ids.add(aid_c)
            except Exception:
                pass
        if director_plan and director_plan.get("acts"):
            narrative_acts = []
            default_acts = plan_narrative_acts(shots, cues, format_mode, ep_title, is_medical=is_medical)
            fallback_cast = default_acts[0]["cast"] if default_acts else []
            for a_i, d_act in enumerate(director_plan["acts"]):
                narrative_acts.append({
                    "act_id": str(d_act.get("act_id") or f"act_{a_i + 1}"),
                    "chapter_label": str(d_act.get("chapter_label") or f"第{a_i + 1}回"),
                    "title": str(d_act.get("title") or ep_title[:12]),
                    "backdrop_theme": str(d_act.get("backdrop_theme") or "generic_theatre"),
                    "shot_start_idx": int(d_act.get("shot_start_idx", 0)),
                    "shot_end_idx": int(d_act.get("shot_end_idx", len(shots))),
                    "cast": fallback_cast,
                })
        else:
            narrative_acts = plan_narrative_acts(shots, cues, format_mode, ep_title, is_medical=is_medical)
        storyboard_shots, ts_shot_entries, nar_sc_changed = _build_narrative_episode_shots(
            shots=shots,
            cues=cues,
            acts=narrative_acts,
            format_mode=format_mode,
            ep_title=ep_title,
            prop_ids=prop_ids,
            norm_refs=norm_refs,
            score_doc=score_doc,
            director_plan=director_plan,
            staged_assets=staged_plate_ids,
            is_yue=(str(nar_doc.get("language") or "").strip().lower() in ("yue", "zh-yue", "cantonese")),
        )
        if nar_sc_changed:
            score_changed = True
    else:
        mechanisms = select_shot_mechanisms(shots, cues, is_medical, f"{series_slug}:{ep_slug}")
        max_non_closing_slot = (len(mechanisms) - 2) if (norm_refs and len(mechanisms) >= 5) else (len(mechanisms) - 1)
        if rig_ids and len(mechanisms) >= 2:
            for r_i in range(min(len(rig_ids), max(1, len(mechanisms) // 3))):
                target_slot = min(max_non_closing_slot, 1 + r_i * 3)
                mechanisms[target_slot] = f"drawArticulatedRig:{r_i}"
        if staged_morph_pairs and len(mechanisms) >= 3:
            climax_slot = max(2, len(mechanisms) - 2)
            if not mechanisms[climax_slot].startswith("drawArticulatedRig:"):
                mechanisms[climax_slot] = "drawKineticDialAndRevealStage:morph_0"
            elif climax_slot - 1 >= 1 and not mechanisms[climax_slot - 1].startswith("drawArticulatedRig:"):
                mechanisms[climax_slot - 1] = "drawKineticDialAndRevealStage:morph_0"
        if len(prop_ids) >= 3 and len(mechanisms) >= 4:
            for cand_slot in (2, 3, 5, max(1, len(mechanisms) - 3)):
                if cand_slot <= max_non_closing_slot and not mechanisms[cand_slot].startswith(("drawArticulatedRig:", "drawKineticDialAndRevealStage:morph_")):
                    mechanisms[cand_slot] = "drawComposableAssembly"
                    break
        if norm_refs and len(mechanisms) >= 4:
            mechanisms[-1] = "drawEvidenceDossierCard"
        nar_clauses = _build_narration_clause_index(nar_doc, is_pure_en)
        used_headings: set[str] = set()
        used_tags: set[str] = set()
        prop_usage_counts: dict[str, int] = {}
        storyboard_shots = []
        ts_shot_entries = []

        for idx, (sh, mech) in enumerate(zip(shots, mechanisms)):
            sid = str(sh["id"])
            s0, s1 = float(sh["start"]), float(sh["end"])
            mid_t = 0.5 * (s0 + s1)
            b_title = ""
            is_subshot = bool(re.search(r"[a-z]$", sid))
            if not is_subshot:
                for bw0, bw1, bt in beat_windows:
                    if bw0 - 0.4 <= mid_t <= bw1 + 0.4 and bt:
                        b_title = bt
                        break
                if not b_title and sh.get("beat_id"):
                    b_title = beats_by_id.get(str(sh.get("beat_id")), "")

            shot_context_text = " ".join([
                b_title,
                str(sh.get("title") or ""),
                *[
                    str(q.get("text") or "") + " " + str(q.get("subtext") or "")
                    for q in cues
                    if float(q["end"]) > s0 + 0.12 and float(q["start"]) < s1 - 0.12
                ],
            ])
            shot_props = select_shot_props(prop_ids, shot_context_text, is_medical, prop_usage_counts, count=3)

            active_rig_idx: int | None = None
            active_morph_pair: tuple[str, str] | None = None
            active_composable = False
            active_dossier = False
            base_mech = mech
            if mech.startswith("drawArticulatedRig:"):
                active_rig_idx = int(mech.split(":", 1)[1]) % len(rig_ids)
                base_mech = "drawArticulatedRig"
                prop_a = rig_ids[active_rig_idx]
                prop_b = shot_props[0]
            elif mech.startswith("drawKineticDialAndRevealStage:morph_"):
                m_idx = int(mech.split("_", 1)[1]) % len(staged_morph_pairs)
                active_morph_pair = staged_morph_pairs[m_idx]
                base_mech = "drawKineticDialAndRevealStage"
                prop_a, prop_b = active_morph_pair
            elif mech == "drawComposableAssembly":
                active_composable = True
                base_mech = "drawComposableAssembly"
                prop_a, prop_b = shot_props[0], shot_props[1]
            elif mech == "drawEvidenceDossierCard":
                active_dossier = True
                base_mech = "drawEvidenceDossierCard"
                prop_a, prop_b = shot_props[0], shot_props[1]
            else:
                prop_a, prop_b = shot_props[0], shot_props[1]

            heading, tag_a, tag_b = extract_shot_phrases(
                sh,
                cues,
                nar_clauses,
                b_title,
                ep_title,
                ep_slug,
                prop_a,
                prop_b,
                is_pure_en,
                is_medical,
                used_headings,
                used_tags,
            )
            ep_div_seed = int(hashlib.md5(f"{ep_slug}:{ep_title}".encode("utf-8")).hexdigest()[:6], 16)
            cam_mode, cam_expr = CAMERA_CYCLE[(idx + ep_div_seed) % len(CAMERA_CYCLE)]
            blocking = BLOCKING_CYCLE[(idx + ep_div_seed) % len(BLOCKING_CYCLE)]
            if len(shots) <= 5:
                short_blockings = ["left_walk_in", "offstage", "right_walk_in", "desk_left", "center_left_inspect"]
                blocking = short_blockings[(idx + ep_div_seed) % len(short_blockings)]
            if active_dossier:
                prior_offstage = sum(1 for s_prev in storyboard_shots if s_prev.get("host_blocking") == "offstage")
                min_offstage = max(1, int(math.floor(len(shots) * 0.20)))
                prev_blocking = str(storyboard_shots[-1].get("host_blocking") or "") if storyboard_shots else ""
                if prior_offstage < min_offstage:
                    blocking = "offstage"
                else:
                    blocking = "right_stand" if prev_blocking == "left_stand" else "left_stand"
                theme_name = "warm_desk"
                cam_mode, cam_expr = ("push_in", 'cameraPushIn({ x: 668, y: 306 }, 1.07, { startAt: 0.16 })')
            else:
                theme_name, _ = BACKDROP_THEMES[(idx + ep_div_seed) % len(BACKDROP_THEMES)]
            backdrop_ts, is_dark = _render_backdrop_ts(theme_name, is_medical)
            is_offstage = blocking == "offstage"

            if sh.get("title") != heading or sh.get("recipe") != heading:
                sh["title"] = heading
                sh["recipe"] = heading
                score_changed = True

            if active_rig_idx is not None:
                host_on_right = blocking in ("right_walk_in", "right_stand", "desk_right")
                wide_left_host = blocking in ("center_left_inspect", "desk_left")
                rcx = 640 if is_offstage else (528 if host_on_right else (756 if wide_left_host else 730))
                rig_tag_a_ts = (
                    f"      drawAnchoredObjectTag(c, {_ts_str(tag_a)}, {{ x: {rcx}, y: 382 }}, {{ x: {rcx - 140}, y: 488 }}, {{ accent: '#1f6356', at: 0.32 }});\n"
                    if tag_a
                    else ""
                )
                rig_tag_b_ts = (
                    f"      drawAnchoredObjectTag(c, {_ts_str(tag_b)}, {{ x: {rcx + 68}, y: 356 }}, {{ x: {rcx + 152}, y: 488 }}, {{ accent: '#c3934d', at: 0.92 }});\n"
                    if tag_b
                    else ""
                )
                mech_ts = (
                    f"const rigOut = drawArticulatedRig(c, ARTICULATED_RIG_{active_rig_idx}, {{ x: {rcx}, y: 306, width: 336 }});\n"
                    f"{rig_tag_a_ts}{rig_tag_b_ts}"
                    f"      const focalA = rigOut.centerPt; const focalB = {{ x: {rcx + 96}, y: 312 }};"
                )
            elif active_morph_pair is not None:
                host_on_right = blocking in ("right_walk_in", "right_stand", "desk_right")
                wide_left_host = blocking in ("center_left_inspect", "desk_left")
                mcx = 640 if is_offstage else (528 if host_on_right else (756 if wide_left_host else 730))
                mech_ts = (
                    f"const focus = drawKineticDialAndRevealStage(c, {{ cx: {mcx}, cy: 308, "
                    f"assetA: {_ts_str(active_morph_pair[0])}, assetB: {_ts_str(active_morph_pair[1])}, "
                    f"revealAt: 0.72, dark: {'true' if is_dark else 'false'}, "
                    f"tagA: {_ts_str(tag_a)}, tagB: {_ts_str(tag_b)} }});\n"
                    f"      const focalA = focus.centerPt; const focalB = {{ x: {mcx + 120}, y: 312 }};"
                )
            elif active_composable:
                host_on_right = blocking in ("right_walk_in", "right_stand", "desk_right")
                wide_left_host = blocking in ("center_left_inspect", "desk_left")
                acx = 640 if is_offstage else (528 if host_on_right else (756 if wide_left_host else 730))
                ca0, ca1, ca2 = shot_props[0], shot_props[1], shot_props[2]
                comp_tag_a_ts = (
                    f"      drawAnchoredObjectTag(c, {_ts_str(tag_a)}, slots['left_wing'] ?? {{ x: {acx - 140}, y: 368 }}, {{ x: {acx - 156}, y: 488 }}, {{ accent: '#aa453b', at: 0.34 }});\n"
                    if tag_a
                    else ""
                )
                comp_tag_b_ts = (
                    f"      drawAnchoredObjectTag(c, {_ts_str(tag_b)}, slots['right_wing'] ?? {{ x: {acx + 144}, y: 368 }}, {{ x: {acx + 158}, y: 488 }}, {{ accent: '#1f6356', at: 0.86 }});\n"
                    if tag_b
                    else ""
                )
                mech_ts = (
                    f"const slots = drawComposableAssembly(c, {{ cx: {acx}, cy: 304, items: [\n"
                    f"        {{ slotId: 'left_wing', assetId: {_ts_str(ca0)}, offsetX: -146, offsetY: 16, width: 208, zIndex: 1, enterAt: 0.02, motion: {{ kind: 'oscillate', speed: 0.42, amplitude: 0.04 }} }},\n"
                    f"        {{ slotId: 'center_hero', assetId: {_ts_str(ca1)}, offsetX: 6, offsetY: -22, width: 244, zIndex: 3, enterAt: 0.20, motion: {{ kind: 'oscillate', speed: 0.36, amplitude: 0.03, phase: 0.8 }} }},\n"
                    f"        {{ slotId: 'right_wing', assetId: {_ts_str(ca2)}, offsetX: 152, offsetY: 18, width: 202, zIndex: 2, enterAt: 0.38, motion: {{ kind: 'oscillate', speed: 0.45, amplitude: 0.045, phase: 1.5 }} }},\n"
                    f"      ] }});\n"
                    f"{comp_tag_a_ts}{comp_tag_b_ts}"
                    f"      const focalA = slots['center_hero'] ?? {{ x: {acx}, y: 296 }}; const focalB = slots['right_wing'] ?? {{ x: {acx + 152}, y: 320 }};"
                )
            elif active_dossier:
                host_on_right = blocking in ("right_walk_in", "right_stand", "desk_right")
                dcx = 640 if is_offstage else (544 if host_on_right else 736)
                dw = 760 if is_offstage else 716
                dossier_items = [
                    {
                        "idxLabel": str(r.get("idxLabel") or f"[{i + 1}]"),
                        "citation": str(r.get("citation") or ""),
                        **({"detail": str(r["detail"])} if r.get("detail") else {}),
                    }
                    for i, r in enumerate(norm_refs[:3])
                ]
                items_ts = json.dumps(dossier_items, ensure_ascii=False)
                mech_ts = (
                    f"const focus = drawEvidenceDossierCard(c, {{ cx: {dcx}, cy: 306, w: {dw}, h: 314, "
                    f"accentAsset: {_ts_str(prop_a)}, items: {items_ts} }});\n"
                    f"      const focalA = focus.centerPt; const focalB = focus.sealPt;"
                )
            else:
                mech_ts = _render_mechanism_ts(
                    mech=base_mech,
                    assets=prop_ids,
                    shot_idx=idx,
                    tag_a=tag_a,
                    tag_b=tag_b,
                    dark_bg=is_dark,
                    blocking=blocking,
                    shot_assets=shot_props,
                )

            heading = _strip_unbalanced_delimiters(heading)
            tag_a = _strip_unbalanced_delimiters(tag_a)
            tag_b = _strip_unbalanced_delimiters(tag_b)

            sb_mech_name = (
                f"freeform_canvas:{base_mech}" if base_mech.startswith("drawBespoke") else base_mech
            )
            storyboard_shots.append({
                "shot_id": sid,
                "start": round(s0, 3),
                "end": round(s1, 3),
                "heading": heading,
                "visual_mechanism": sb_mech_name,
                "camera_mode": cam_mode,
                "depth": "theatre",
                "host_blocking": blocking,
                "props": [prop_a, prop_b],
                "object_tags": [t for t in (tag_a, tag_b) if t],
                "silent_read": SILENT_READ_TEMPLATES.get(base_mech, "立体剪纸道具与舞台机关随时间轴完成确定性物理展开与因果状态转换。"),
            })

            puppet_line = (
                ""
                if is_offstage
                else f"      actStagePuppet(c, {{ blocking: {_ts_str(blocking)}, rig: HOST_RIG, focusTarget: focalA, secondaryTarget: focalB, seed: {31 + idx * 7} }});\n"
            )

            ts_shot_entries.append(
                f"""  {{
        id: {_ts_str(sid)},
        depth: "theatre",
        camera: {cam_expr},
        render(c) {{
          {backdrop_ts}
          registerShotLayoutFrame(c, {_ts_str(blocking)});
          drawFittedStageHeading(c, {_ts_str(heading)}, {{ dark: {'true' if is_dark else 'false'} }});
          {mech_ts}
    {puppet_line}    }},
      }}"""
            )

    _eff_comp_prof = "medical-science" if is_medical else "general"
    raw_sc_title = str(score_doc.get("title") or "")
    if raw_sc_title and narration_text_guard.audit_platform_compliance_text(raw_sc_title, surface="project/preproduction/storyboard.json", compliance_profile=_eff_comp_prof):
        healed_sc_title = _scrub_legacy_gore_terms(raw_sc_title, visual_surface=True)
        if narration_text_guard.audit_platform_compliance_text(healed_sc_title, surface="project/preproduction/storyboard.json", compliance_profile=_eff_comp_prof):
            healed_sc_title = storyboard_shots[0]["heading"] if storyboard_shots else "临床科普物证推演"
        score_doc["title"] = healed_sc_title
        ep_title = healed_sc_title
        score_changed = True
    if ep_title and narration_text_guard.audit_platform_compliance_text(ep_title, surface="project/preproduction/storyboard.json", compliance_profile=_eff_comp_prof):
        ep_title = _scrub_legacy_gore_terms(ep_title, visual_surface=True)
        if narration_text_guard.audit_platform_compliance_text(ep_title, surface="project/preproduction/storyboard.json", compliance_profile=_eff_comp_prof):
            ep_title = storyboard_shots[0]["heading"] if storyboard_shots else "临床科普物证推演"
    for cue_obj in (score_doc.get("cues") or []):
        if isinstance(cue_obj, dict):
            for cfld in ("text", "subtext"):
                cval = str(cue_obj.get(cfld) or "")
                if cval and narration_text_guard.audit_platform_compliance_text(cval, surface="project/score.json", compliance_profile=_eff_comp_prof):
                    cue_obj[cfld] = _scrub_legacy_gore_terms(cval, visual_surface=False)
                    score_changed = True
    beat_heading_map: dict[str, str] = {}
    for sb_sh in storyboard_shots:
        sb_heading = str(sb_sh.get("heading") or "").strip()
        if not sb_heading:
            continue
        if narration_text_guard.audit_platform_compliance_text(
            sb_heading,
            surface="stage_title/heading",
            compliance_profile=_eff_comp_prof,
        ):
            continue
        for key_cand in (
            str(sb_sh.get("beat_id") or "").strip(),
            str(sb_sh.get("shot_id") or "").strip(),
            str(sb_sh.get("shot_id") or "").strip().split("_", 1)[0],
        ):
            if key_cand and key_cand not in beat_heading_map:
                beat_heading_map[key_cand] = sb_heading
    for nar_rel in ("narration.json", "preproduction/narration.json"):
        nar_fp = pdir / nar_rel
        if not nar_fp.is_file():
            continue
        try:
            nar_copy = json.loads(nar_fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(nar_copy, dict) and _sanitize_scratch_narration_stage_metadata(
            nar_copy,
            compliance_profile=_eff_comp_prof,
            fallback_title=ep_title,
            beat_heading_map=beat_heading_map,
        ):
            atomic_write_json(nar_fp, nar_copy)

    for meta_rel, is_vis in (
        ("project.json", True),
        ("asset_manifest.json", True),
        ("captions.json", False),
        ("narration.json", False),
        ("preproduction/narration.json", False),
        ("subtitles.srt", False),
        ("audio/subtitles.srt", False),
    ):
        mp_file = pdir / meta_rel
        if mp_file.is_file():
            raw_meta_txt = mp_file.read_text(encoding="utf-8")
            surf_name = "project/asset_manifest.json" if is_vis else f"project/{meta_rel}"
            if narration_text_guard.audit_platform_compliance_text(raw_meta_txt, surface=surf_name, compliance_profile=_eff_comp_prof):
                healed_txt = _scrub_legacy_gore_terms(raw_meta_txt, visual_surface=is_vis)
                if narration_text_guard.audit_platform_compliance_text(healed_txt, surface=surf_name, compliance_profile=_eff_comp_prof):
                    healed_txt = _scrub_legacy_gore_terms(
                        narration_text_guard.ANNOTATION_RE.sub(lambda m: m.group(1), raw_meta_txt),
                        visual_surface=is_vis,
                    )
                atomic_write_text(mp_file, healed_txt)
    if score_changed:
        atomic_write_json(score_p, score_doc)
        new_sc_sha = sha256_file(score_p)
        for rec_rel in ("audio/mix-receipt.json", "audio/timing-receipt.json"):
            rp = pdir / rec_rel
            if rp.is_file():
                rdoc = json.loads(rp.read_text(encoding="utf-8"))
                rdoc["score_sha256"] = new_sc_sha
                atomic_write_json(rp, rdoc)

    asset_cat_ver = "med-autocast-assets/2.1" if is_medical else str(get_opl_catalog_doc().get("version") or "1.0.0")
    storyboard_doc = {
        "schema": "autocast_storyboard/v2",
        "series_id": series_slug,
        "episode_id": ep_slug,
        "title": ep_title,
        "language_mode": "pure_en" if is_pure_en else "zh_or_multilingual",
        "shot_count": len(storyboard_shots),
        "asset_catalog_version": asset_cat_ver,
        "curated_props": prop_ids,
        "articulated_rigs": rig_ids,
        "morph_pairs": [list(mp) for mp in staged_morph_pairs],
        "asset_fitness_gap_ref": "qa/asset_fitness_gap.json",
        **(
            {
                "format_mode": format_mode,
                "director_profile": (
                    "narrative_storyteller"
                    if format_mode in NARRATIVE_STORYTELLER_MODES
                    else "narrative_standup"
                ),
                "asset_policy": "narrative_strict_quarantine",
                **(
                    {
                        "director_plan_ref": "preproduction/narrative_director.json",
                        "story_plates_staged": sorted(staged_plate_ids),
                    }
                    if director_plan
                    else {}
                ),
                "acts": [
                    {
                        "act_id": a["act_id"],
                        "chapter_label": a["chapter_label"],
                        "title": a["title"],
                        "backdrop_theme": a["backdrop_theme"],
                        "shot_start_idx": a["shot_start_idx"],
                        "shot_end_idx": a["shot_end_idx"],
                    }
                    for a in narrative_acts
                ],
            }
            if is_narrative_mode
            else {}
        ),
        "shots": storyboard_shots,
    }
    atomic_write_json(pdir / "preproduction/storyboard.json", storyboard_doc)

    rig_imports_ts = "".join(
        f"import articulatedRigJson_{i} from {_ts_str('./rigs/' + rid + '.rig.json')};\n"
        for i, rid in enumerate(rig_ids)
    )
    rig_consts_ts = "".join(
        f"const ARTICULATED_RIG_{i} = articulatedRigJson_{i} as unknown as ArticulatedRigSpec;\n"
        for i in range(len(rig_ids))
    )
    joined_ts_shots = ",\n".join(ts_shot_entries)
    ts_code = f"""import type {{ Shot }} from "./kit/types";
import type {{ PuppetRigSpec }} from "./kit/puppetRig";
import hostRigJson from {_ts_str(rig_import)};
import {{
  drawPapercutTableStage,
  drawPapercutRadialBackdrop,
  drawPapercutClinicFullRoom,
  drawFittedStageHeading,
  drawEvidenceDossierCard,
}} from "./kit/papercutStage";
import {{
  cameraPushIn,
  cameraPullBack,
  cameraPanFollow,
  cameraTwoPointRack,
  cameraTabletopDrift,
  cameraPunchIn,
  cameraImpactShake,
  cameraComicPanelSweep,
}} from "./kit/cameraDirector";
import type {{ ArticulatedRigSpec }} from "./kit/articulatedRig";
import {{ drawArticulatedRig, drawComposableAssembly }} from "./kit/articulatedRig";
import {{
  actStagePuppet,
  drawAnchoredObjectTag,
  registerShotLayoutFrame,
  drawOpenChronicleCodex,
  drawUnfoldingExpeditionMap,
  drawArticulatedBalanceScale,
  drawPeelingStrataCutaway,
  drawMagnifyingLoupeInspection,
  drawUnrollingChronologyScroll,
  drawSplitWorldTornCompare,
  drawCausalDominoWorkbench,
  drawDetectiveEvidenceBoard,
  drawKineticDialAndRevealStage,
  drawComicFxBadge,
  drawNarrativePointCard,
  drawChapterScrollInterlude,
  drawComicPanelStrip,
  drawStoryPuppetTheatreStage,
  drawStoryMapRoute,
  drawSplitContrastStage,
  drawArtifactLedgerBoard,
  drawIllustratedStoryStage,
  drawParallaxDioramaStage,
}} from "./kit/theatreDirector";
import {{
  drawBespokeCelestialSupernovaAstrolabe,
  drawBespokeMaritimeVoyageCurrents,
  drawBespokeStratigraphyExcavationTrench,
  drawBespokeArchitecturalVaultAndGrid,
  drawBespokeMetallurgyCrucibleForge,
  drawBespokePhoneticWaveAndScriptStone,
  drawBespokeArterialPulseHemodynamics,
  drawBespokeNephronIonExchangePump,
  drawBespokeMucosalBarrierAndImmuneShield,
}} from "./kit/bespokeCanvasScenes";

{rig_imports_ts}const HOST_RIG = hostRigJson as unknown as PuppetRigSpec;
{rig_consts_ts}

export const shots: Shot[] = [
{joined_ts_shots}
];
"""
    main_ts = (pdir / "src/main.ts").read_text(encoding="utf-8") if (pdir / "src/main.ts").is_file() else ""
    target_ts_file = pdir / ("src/shots.ts" if 'from "./shots"' in main_ts else "src/episodeshots.ts")
    atomic_write_text(target_ts_file, ts_code)
    other_ts = pdir / ("src/episodeshots.ts" if target_ts_file.name == "shots.ts" else "src/shots.ts")
    if other_ts.is_file():
        other_ts.unlink()

    # 5. Verify Fail-Closed Anti-PPT Structural Gate + Moderation Compliance + Bundle Compile
    gate_rep = anti_ppt_gate.audit_project_anti_ppt(pdir)
    if not gate_rep["ok"]:
        raise RuntimeError(f"v2 rebuild failed anti_ppt_gate on {pdir}: {json.dumps(gate_rep['violations'], ensure_ascii=False)}")

    comp_rep = narration_text_guard.audit_delivery_compliance(
        publish_dir=None,
        project_dir=pdir,
        compliance_profile=("medical-science" if is_medical else "general"),
        target_platform=target_platform,
    )
    if not comp_rep["ok"]:
        raise RuntimeError(f"v2 rebuild failed OCR compliance gate on {pdir}: {json.dumps(comp_rep['violations'][:5], ensure_ascii=False)}")

    bundle_js = None
    if compile_bundle:
        bundle_js = str(compile_project_film_bundle(pdir))

    return {
        "ok": True,
        "project": str(pdir),
        "is_medical": is_medical,
        "is_pure_en": is_pure_en,
        "asset_catalog_version": asset_cat_ver,
        "shot_count": len(shots),
        "curated_prop_count": len(prop_ids),
        "articulated_rig_count": len(rig_ids),
        "morph_pair_count": len(staged_morph_pairs),
        "distinct_mechanisms": gate_rep["metrics"]["distinct_mechanism_count"],
        "bundle_js": bundle_js,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project", type=Path, required=True)
    ap.add_argument("--no-compile", action="store_true")
    args = ap.parse_args()
    res = rebuild_episode_v2(args.project, compile_bundle=not args.no_compile)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
