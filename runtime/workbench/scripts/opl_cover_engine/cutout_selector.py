#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Account-agnostic cutout semantic retrieval, anatomical guards, dHash dedup, and batch QA."""
from __future__ import annotations

from collections import Counter, OrderedDict
import hashlib
import math
import os
import re
from pathlib import Path
from typing import Any, Callable

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]
try:
    import jieba  # type: ignore[import-untyped]
    jieba.setLogLevel(30)
except Exception:  # pragma: no cover
    jieba = None

GRAPHIC_PATHOLOGY_COVER_TOKENS: tuple[str, ...] = (
    "plantar_ulcer", "foot_ulcer", "skin_ulcer", "open_ulcer", "pressure_ulcer", "bedsore",
    "bed_sore", "ulcerated", "keloid", "melena", "tarry_stool", "bloody_stool", "hematochezia",
    "purulent", "abscess", "necrosis", "necrotic", "gangrene", "open_wound",
    "intracerebral_hematoma", "rupture_intracerebral", "pus_", "_pus", "足底溃疡", "溃烂",
    "褥疮", "压疮", "流脓", "化脓", "脓液", "脓肿", "黑便", "柏油样黑便", "柏油黑便", "便血",
    "坏疽", "瘢痕疙瘩", "出血创面",
)
_SHARED_DEVICE_HAZARDS: tuple[str, ...] = (
    "iv_hydration", "iv_bag", "iv_drip", "infusion_bag", "syringe", "hypodermic", "autoinjector",
    "blood_draw_needle", "glp1_pen", "incretin_pen", "injection_pen", "insulin_pen",
    "prefilled_pen", "注射笔", "注射器", "针管", "采血针", "输液袋", "吊瓶", "减重针", "减肥针", "瘦瘦针",
)
MEDICAL_HAZARD_ASSET_TOKENS: tuple[str, ...] = (
    "thiamine_bag", "injection", "needle", "针头", *_SHARED_DEVICE_HAZARDS, *GRAPHIC_PATHOLOGY_COVER_TOKENS,
)
GENERIC_TEMPLATE_ASSET_SUFFIXES: tuple[str, ...] = (
    "_treated_healthy_relieved_papercut_v2", "_clinical_followup_instrument_papercut_v2", "_untreated_pathology_state_papercut_v2",
)
_MALE_ANATOMY_TOKENS = ("bph", "prostate", "前列腺", "male_hypogonadism", "testosterone", "睾酮", "男性")
_FEMALE_REPRO_TOKENS = ("uterus", "uterine", "ovary", "ovaries", "endometrium", "menstru", "cervix", "子宫", "卵巢", "痛经", "绝经")
_ORGAN_DOMAIN_CLUSTERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("breast", ("breast", "mammary", "mammogra", "birads", "bi-rads", "乳腺", "乳房", "钼靶")),
    ("thyroid_neck", ("thyroid", "thyroidectomy", "goiter", "parathyroid", "甲状腺", "大脖子", "甲亢", "甲减")),
    ("colon_rectum", ("colon", "colorectal", "rectal", "rectum", "sigmoid", "mcrc", "结肠", "直肠", "大肠", "肠癌", "肠息肉", "肠镜")),
    ("eye", ("retina", "ophthalm", "glaucoma", "cataract", "myopia", "macula", "眼底", "青光眼", "白内障", "视网膜", "眼科", "近视")),
    ("dental", ("dental", "enamel", "caries", "periodont", "牙釉质", "蛀牙", "龋齿", "牙周", "拔牙", "智齿")),
)
STOPWORDS: frozenset[str] = frozenset({
    "风险", "报告", "机制", "科普", "指南", "临床", "分析", "常见", "问题", "健康", "疾病", "症状", "治疗", "检查", "患者", "医生", "大夫", "人体", "身体",
    "怎么", "如何", "为何", "为什么", "什么", "哪些", "到底", "其实", "竟然", "居然", "别再", "先看", "记住", "分清", "一起", "一个", "一种", "这个", "那个",
    "还是", "可能", "注意", "避免", "建议", "方法", "办法", "真相", "误区", "背后", "秘密", "故事", "系列", "第集", "合集", "英文", "双语", "解析", "解读",
    "拆解", "手册", "粤语", "cantonese", "papercut", "paper", "theatre", "theater", "medical", "general", "science", "state", "asset", "cover", "hero",
    "item", "card", "board", "v1", "v2", "v3", "png", "webp", "jpg", "the", "and", "for", "with", "from", "into", "that", "this", "what", "why", "how",
    "when", "your", "are", "not", "can", "all", "new",
})
ONTOLOGY_CLUSTERS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("房颤", "心房颤动", "早搏", "心律", "心悸", "心电图", "ecg", "afib", "pvc", "holter", "传导阻滞", "起搏器"), ("heart", "cardiac", "ecg", "ekg", "pacemaker", "holter", "atrial", "valve", "心脏", "心电", "动脉")),
    (("高血压", "血压", "降压", "高压", "低压", "hypertension", "dash", "原醛", "醛固酮"), ("sphygmomanometer", "cuff", "bp", "pressure", "hypertension", "heart", "adrenal", "血压计", "袖带", "肾上腺")),
    (("血脂", "胆固醇", "ldl", "他汀", "斑块", "颈动脉", "甘油三酯", "lipids", "statin", "plaque", "apob"), ("artery", "vessel", "plaque", "cholesterol", "lipid", "statin", "vascular", "血管", "斑块", "动脉")),
    (("血栓", "脑梗", "卒中", "中风", "stroke", "thrombus", "embol"), ("brain", "clot", "thrombus", "vessel", "cerebral", "stroke", "脑", "血栓", "血管")),
    (("心衰", "超声心动", "echocardiography", "心室", "瓣膜"), ("heart", "echo", "ultrasound", "valve", "cardiac", "心脏", "超声")),
    (("甲状腺", "甲减", "甲亢", "优甲乐", "桥本", "大脖子", "甲状腺肿", "碘盐", "加碘", "thyroid", "tsh", "ti-rads", "tirads", "goiter", "iodine", "iodized"), ("thyroid", "butterfly", "neck", "nodule", "endocrine", "salt", "iodine", "goiter", "甲状腺", "结节", "盐")),
    (("糖尿病", "血糖", "胰岛素", "糖化", "cgm", "diabetes", "glucose", "insulin"), ("pancreas", "glucose", "meter", "cgm", "insulin", "sugar", "血糖", "胰腺")),
    (("痛风", "尿酸", "高尿酸", "gout", "uric"), ("joint", "toe", "foot", "crystal", "urate", "kidney", "尿酸", "结晶", "关节", "足")),
    (("骨质疏松", "骨密度", "骨龄", "钙", "维生素d", "osteoporosis", "bone"), ("bone", "skeleton", "femur", "spine", "calcium", "density", "骨", "脊柱")),
    (("乳腺", "bi-rads", "birads", "钼靶", "breast"), ("breast", "mammogram", "ultrasound", "nodule", "乳腺", "钼靶")),
    (("牙", "黄斑牙", "氟斑牙", "蛀牙", "龋齿", "牙釉质", "牙龈", "口腔", "氟", "tooth", "teeth", "dental", "cavity", "caries", "fluoride", "enamel", "molar"), ("tooth", "dental", "molar", "enamel", "caries", "oral", "fluoride", "gingiva", "牙", "龋")),
    (("盲测", "磁疗", "伪科学", "骗局", "智商税", "神药", "quackery", "mesmer", "fraud", "placebo", "blind_test", "magnetic"), ("fraud", "myth", "shield", "nmpa", "balance", "scale", "placebo", "伪科学", "验真")),
    (("胃镜", "胃炎", "反流", "幽门", "hp", "gerd", "gastritis", "gastroscopy"), ("stomach", "esophagus", "gastro", "endoscop", "pylori", "胃", "食管", "幽门")),
    (("肠镜", "息肉", "结直肠", "便秘", "腹泻", "colonoscopy", "polyp", "colorectal", "ibd"), ("colon", "intestin", "bowel", "polyp", "microbiome", "肠", "息肉")),
    (("脂肪肝", "转氨酶", "肝脏", "乙肝", "肝硬化", "liver", "alt", "ast", "masld"), ("liver", "hepatic", "hepatocyte", "肝", "转氨酶")),
    (("胆结石", "胆囊", "胆红素", "胰腺炎", "gallstone", "biliary", "pancreatitis"), ("gallbladder", "bile", "stone", "pancreas", "胆", "胰")),
    (("饮食", "膳食", "营养", "地中海", "蛋白质", "纤维", "nutrition", "diet"), ("plate", "food", "bowl", "fiber", "vegetable", "mediterranean", "餐盘", "膳食", "蔬菜")),
    (("肺结节", "磨玻璃", "肺癌", "哮喘", "慢阻肺", "ct", "lung", "asthma", "copd"), ("lung", "pulmonary", "airway", "bronch", "ct", "gantry", "inhaler", "肺", "气管", "呼吸")),
    (("鼻窦", "鼻炎", "洗鼻", "鼻内镜", "喉镜", "咽炎", "扁桃体", "sinus", "throat", "tonsil", "ent"), ("sinus", "nasal", "nose", "throat", "larynx", "tonsil", "endoscop", "鼻", "咽", "喉")),
    (("耳石", "眩晕", "耳鸣", "听力", "vertigo", "ear", "cochlea"), ("ear", "cochlea", "vestibul", "inner_ear", "耳", "前庭")),
    (("腰突", "椎间盘", "腰痛", "颈椎", "坐骨神经", "脊柱", "狭窄", "disc", "spine", "lumbar", "cervical"), ("spine", "vertebra", "disc", "lumbar", "cervical", "sciatic", "腰椎", "颈椎", "椎间盘", "脊柱")),
    (("膝盖", "关节", "半月板", "痛风", "滑膜", "knee", "meniscus", "arthritis"), ("knee", "joint", "cartilage", "meniscus", "膝", "关节")),
    (("失眠", "睡眠", "打鼾", "呼吸暂停", "助眠", "助眠药", "安眠药", "跌倒", "夜起", "起夜", "sleep", "sleeping", "insomnia", "apnea", "cpap", "fall", "sedative"), ("moon", "bed", "pillow", "sleep", "brain", "cpap", "airway", "pill", "blister", "nightlight", "sleep_mask", "alarm", "睡眠", "枕", "呼吸机", "药", "夜灯")),
    (("焦虑", "抑郁", "倦怠", "情绪", "压力", "anxiety", "burnout", "stress"), ("brain", "neuro", "mind", "breath", "journal", "大脑", "神经", "情绪")),
    (("痴呆", "认知", "记忆", "阿尔茨海默", "dementia", "moca", "mmse", "hippocamp"), ("brain", "hippocamp", "neuron", "memory", "synapse", "mri", "脑", "记忆", "海马")),
    (("偏头痛", "头痛", "migraine", "headache"), ("brain", "head", "vessel", "nerve", "头痛", "偏头痛")),
    (("肾结石", "肾病", "蛋白尿", "肌酐", "尿毒症", "kidney", "renal", "ckd", "egfr"), ("kidney", "renal", "nephron", "ureter", "stone", "肾", "蛋白尿")),
    (("前列腺", "bph", "psa", "排尿", "睾酮", "prostate", "testosterone"), ("prostate", "bladder", "urolog", "前列腺", "膀胱")),
    (("子宫", "卵巢", "多囊", "pcos", "月经", "痛经", "更年期", "绝经", "hpv", "宫颈", "备孕", "孕"), ("uterus", "ovary", "cervix", "hormone", "pelvic", "子宫", "卵巢", "宫颈")),
    (("白内障", "青光眼", "干眼", "近视", "视网膜", "眼", "eye", "glaucoma", "cataract", "retina"), ("eye", "retina", "lens", "cornea", "optic", "glaucoma", "眼", "视网膜", "晶状体")),
    (("皮炎", "湿疹", "痤疮", "玫瑰痤疮", "荨麻疹", "脱发", "防晒", "皮肤", "skin", "eczema", "acne"), ("skin", "dermis", "follicle", "rash", "cream", "皮肤", "毛囊")),
    (("带状疱疹", "疫苗", "hpv疫苗", "流感", "抗体", "免疫", "vaccine", "immunity", "antibody"), ("shield", "antibody", "immune", "cell", "lymph", "t_cell", "macrophage", "免疫", "抗体", "盾")),
    (("儿童", "孩子", "宝宝", "生长", "身高", "性早熟", "发烧", "pediatric", "child", "growth"), ("child", "growth", "ruler", "thermometer", "pediatr", "儿童", "体温")),
    (("体检", "肿瘤标志物", "筛查", "化验单", "报告单", "血常规", "checkup", "screening", "biomarker"), ("microscope", "lab", "report", "chart", "magnifier", "flask", "slide", "报告", "显微镜", "化验")),
    (("飞机", "航空", "空难", "黑匣子", "雷达", "管制", "大峡谷", "超音速", "aviation", "aircraft", "radar", "blackbox"), ("aircraft", "plane", "radar", "cockpit", "altimeter", "compass", "turbine", "jet", "flight", "航空", "雷达", "黑匣子")),
    (("桥", "天桥", "螺母", "坍塌", "建筑", "钢结构", "塔", "bridge", "bolt", "walkway", "structural"), ("bridge", "arch", "beam", "girder", "truss", "bolt", "nut", "blueprint", "caliper", "tower", "桥", "螺母", "结构")),
    (("船", "游船", "泰晤士", "污水", "下水道", "排污", "航海", "海战", "ship", "sewer", "thames", "vessel", "maritime"), ("ship", "boat", "hull", "anchor", "compass", "pipe", "valve", "sewer", "water", "wheel", "steamboat", "船", "锚", "管道")),
    (("铁路", "铁轨", "地铁", "新干线", "火车", "轨距", "车站", "rail", "train", "metro", "subway"), ("rail", "train", "locomotive", "track", "ticket", "signal", "gauge", "station", "铁轨", "列车", "信号")),
    (("青铜", "考古", "发掘", "陶器", "文物", "博物馆", "三星堆", "马王堆", "bronze", "archaeolog", "museum", "tomb"), ("bronze", "vase", "amphora", "urn", "trowel", "artifact", "relic", "statue", "mask", "ceramic", "青铜", "陶", "文物")),
    (("文字", "碑文", "书", "手稿", "档案", "印欧语", "语言", "暗语", "词源", "罗塞塔", "script", "manuscript", "language"), ("scroll", "parchment", "manuscript", "book", "tablet", "wax", "seal", "quill", "ink", "codex", "卷轴", "羊皮纸", "印章")),
    (("史诗", "战争", "盾牌", "头盔", "刀剑", "城邦", "帝国", "王朝", "epic", "battle", "shield", "helmet", "empire"), ("shield", "helmet", "sword", "armor", "banner", "crest", "crown", "coin", "castle", "盾", "头盔", "皇冠")),
    (("货币", "账本", "金融", "税", "贸易", "商道", "市场", "经济", "gold", "tax", "trade", "money", "ledger"), ("coin", "scale", "balance", "ledger", "abacus", "chest", "purse", "map", "caravan", "金币", "天平", "账本")),
    (("法医", "造假", "伪造", "显微镜", "同位素", "鉴定", "破案", "悬案", "forensic", "fake", "hoax", "isotope"), ("magnifier", "microscope", "loupe", "balance", "scale", "fingerprint", "dossier", "lamp", "放大镜", "显微镜")),
    (("地图", "指南针", "驿站", "国境", "丝绸之路", "地理", "气候", "台风", "map", "compass", "border", "typhoon"), ("compass", "map", "globe", "astrolabe", "sextant", "barometer", "lantern", "指南针", "星盘", "地图")),
    (("酒店", "餐桌", "礼仪", "茶", "咖啡", "酒", "香料", "盐", "糖", "hotel", "tea", "coffee", "spice", "salt"), ("cup", "teapot", "kettle", "chalice", "goblet", "spice", "jar", "key", "bell", "cutlery", "茶", "杯", "瓶")),
    (("城市", "电网", "水厂", "供水", "电梯", "冰箱", "空调", "管道", "urban", "grid", "power", "water"), ("gear", "valve", "pipe", "transformer", "clock", "lamp", "meter", "blueprint", "齿轮", "阀门", "仪表")),
    (("木塔", "万神殿", "斗拱", "穹顶", "柱廊", " pagodas", "pagoda", "pantheon", "dome", "dougong"), ("pagoda", "pantheon", "dome", "temple", "arch", "pillar", "blueprint", "timber", "木塔", "穹顶", "神庙", "建筑")),
    (("牵星板", "航海", "独木舟", "星图", "星盘", "六分仪", "洋流", "kamal", "polynesian", "canoe", "stick_chart"), ("canoe", "outrigger", "star", "astrolabe", "sextant", "compass", "ship", "vessel", "独木舟", "星象", "罗盘", "航海")),
    (("符木", "骑缝章", "契约", "印章", "蜡印", "过所", "关防", "tally", "contract", "seal", "indenture"), ("tally", "seal", "wax", "passport", "scroll", "bulla", "tablet", "parchment", "契约", "印章", "蜡印", "竹简")),
    (("冰窖", "风塔", "降温", "冷藏", "制冰", "冰块", "yakhchal", "ice_pit", "icehouse", "refrigerat"), ("yakhchal", "ice", "snow", "dome", "kiln", "wind", "thermo", "pot", "冰窖", "风塔", "冰")),
)

_DHASH_CACHE: OrderedDict[tuple[str, int, int], int | None] = OrderedDict()
_BORDER_QA_CACHE: OrderedDict[tuple[str, int, int], dict[str, Any]] = OrderedDict()
_CACHE_MAX = 2048


def _lru_put(cache: OrderedDict[Any, Any], key: Any, val: Any) -> Any:
    cache[key] = val
    cache.move_to_end(key)
    while len(cache) > _CACHE_MAX:
        cache.popitem(last=False)
    return val


def has_cover_hazard_tokens(asset_id: str, hay: str = "") -> bool:
    aid_low, hay_low = str(asset_id or "").lower(), str(hay or "").lower()
    if aid_low and any(tok in aid_low for tok in MEDICAL_HAZARD_ASSET_TOKENS):
        return True
    return bool(hay_low and (any(tok in hay_low for tok in GRAPHIC_PATHOLOGY_COVER_TOKENS) or any(tok in hay_low for tok in _SHARED_DEVICE_HAZARDS)))


def inspect_cutout_alpha_and_border(path: Path | str | None, *, max_corner_alpha: int = 16, min_transparent_ratio: float = 0.04) -> dict[str, Any]:
    """Reject opaque 4-corners and padded unmatted dark-box/rectangular cutout cards."""
    if path is None:
        return {"ok": False, "reason": "missing_cutout_path"}
    if Image is None:
        return {"ok": True, "reason": "pillow_unavailable"}
    try:
        rp = os.path.realpath(str(path))
        st = os.stat(rp)
    except OSError:
        return {"ok": False, "reason": "unreadable_cutout_path"}
    ck = (rp, st.st_mtime_ns, st.st_size)
    if ck in _BORDER_QA_CACHE:
        _BORDER_QA_CACHE.move_to_end(ck)
        return _BORDER_QA_CACHE[ck]
    try:
        import numpy as np
        with Image.open(rp) as raw:
            arr = np.asarray(raw.convert("RGBA"))
        h, w, _ = arr.shape
        if h < 8 or w < 8:
            return _lru_put(_BORDER_QA_CACHE, ck, {"ok": False, "reason": "cutout_too_small"})
        a = arr[..., 3]
        corners = [int(a[0, 0]), int(a[0, w - 1]), int(a[h - 1, 0]), int(a[h - 1, w - 1])]
        trans_ratio = float((a < 16).mean())
        ys, xs = np.nonzero(a >= 25)
        if any(c > max_corner_alpha for c in corners):
            res: dict[str, Any] = {"ok": False, "reason": "opaque_image_corners", "corners": corners}
        elif len(ys) == 0:
            res = {"ok": False, "reason": "empty_foreground_alpha", "corners": corners}
        elif trans_ratio < min_transparent_ratio:
            res = {"ok": False, "reason": "insufficient_transparency", "transparent_ratio": round(trans_ratio, 4)}
        else:
            sub = arr[int(ys.min()) : int(ys.max()) + 1, int(xs.min()) : int(xs.max()) + 1]
            sub_a = sub[..., 3]
            bh, bw, _ = sub.shape
            fill_ratio = float((sub_a >= 220).mean())
            if bh >= 32 and bw >= 32:
                k, s = max(3, min(16, bh // 16, bw // 16)), max(2, min(10, bh // 20, bw // 20))
                bc = [float((sub_a[:k, :k] >= 200).mean()), float((sub_a[:k, -k:] >= 200).mean()), float((sub_a[-k:, :k] >= 200).mean()), float((sub_a[-k:, -k:] >= 200).mean())]
                strips = (sub[:s, :, :], sub[-s:, :, :], sub[:, :s, :], sub[:, -s:, :])
                sop = [float((sa[..., 3] >= 200).mean()) for sa in strips]
                sdark = []
                for sa in strips:
                    m = sa[..., 3] >= 180
                    if np.any(m):
                        rgb = sa[m][:, :3].astype(np.float32)
                        sdark.append(float(((0.299 * rgb[:, 0] + 0.587 * rgb[:, 1] + 0.114 * rgb[:, 2]) < 68.0).mean()))
                    else:
                        sdark.append(0.0)
                is_dark = (fill_ratio >= 0.90 and sum(c >= 0.75 for c in bc) >= 3 and sum(o >= 0.80 for o in sop) >= 3 and sum(d >= 0.45 for d in sdark) >= 2) or (sum(o >= 0.85 and d >= 0.60 for o, d in zip(sop, sdark)) >= 3 and sum(c >= 0.65 for c in bc) >= 3)
                is_rect = fill_ratio >= 0.975 and all(c >= 0.90 for c in bc) and all(o >= 0.92 for o in sop)
                if is_dark:
                    res = {"ok": False, "reason": "opaque_dark_box_frame", "fill_ratio": round(fill_ratio, 3), "bbox_corners": [round(c, 2) for c in bc], "strip_dark": [round(d, 2) for d in sdark]}
                elif is_rect:
                    res = {"ok": False, "reason": "unmatted_rectangular_box", "fill_ratio": round(fill_ratio, 3), "bbox_corners": [round(c, 2) for c in bc]}
                else:
                    res = {"ok": True, "reason": "ok", "corners": corners, "fill_ratio": round(fill_ratio, 3)}
            else:
                res = {"ok": True, "reason": "ok", "corners": corners, "fill_ratio": round(fill_ratio, 3)}
    except Exception as exc:
        res = {"ok": False, "reason": f"cutout_decode_error:{type(exc).__name__}"}
    return _lru_put(_BORDER_QA_CACHE, ck, res)


def is_record_cover_eligible(rec: dict[str, Any], *, verify_pixels: bool = True) -> bool:
    if not isinstance(rec, dict) or rec.get("cover_eligible") is False:
        return False
    disc = rec.get("discovery")
    if isinstance(disc, dict) and disc.get("cover_eligible") is False:
        return False
    if has_cover_hazard_tokens(str(rec.get("asset_id") or rec.get("id") or "").strip(), str(rec.get("hay") or "")):
        return False
    return not (verify_pixels and rec.get("path") is not None and not inspect_cutout_alpha_and_border(rec["path"]).get("ok", False))


def anatomical_domain_conflict(query_text: str, rec_hay: str) -> bool:
    q_low, h_low = (query_text or "").lower(), (rec_hay or "").lower()
    qm, qf = any(t in q_low for t in _MALE_ANATOMY_TOKENS), any(t in q_low for t in _FEMALE_REPRO_TOKENS)
    if (qm and not qf and any(t in h_low for t in _FEMALE_REPRO_TOKENS)) or (qf and not qm and any(t in h_low for t in _MALE_ANATOMY_TOKENS)):
        return True
    qo = {n for n, ts in _ORGAN_DOMAIN_CLUSTERS if any(t in q_low for t in ts)}
    if qo:
        ho = {n for n, ts in _ORGAN_DOMAIN_CLUSTERS if any(t in h_low for t in ts)}
        if ho and ho.isdisjoint(qo):
            return True
    return False


def hamming_dist(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def cutout_dhash(path: Path) -> int | None:
    if Image is None:
        return None
    try:
        rp = os.path.realpath(str(path))
        st = os.stat(rp)
    except OSError:
        return None
    ck = (rp, st.st_mtime_ns, st.st_size)
    if ck in _DHASH_CACHE:
        _DHASH_CACHE.move_to_end(ck)
        return _DHASH_CACHE[ck]
    try:
        with Image.open(rp) as raw:
            rgba = raw.convert("RGBA")
            flat = Image.alpha_composite(Image.new("RGBA", rgba.size, (128, 128, 128, 255)), rgba).convert("L").resize((9, 8), Image.Resampling.LANCZOS)
            px = list(flat.get_flattened_data() if hasattr(flat, "get_flattened_data") else flat.getdata())
        bits = 0
        for row in range(8):
            base = row * 9
            for col in range(8):
                bits = (bits << 1) | (1 if px[base + col] < px[base + col + 1] else 0)
        val: int | None = bits
    except Exception:
        val = None
    return _lru_put(_DHASH_CACHE, ck, val)


def is_visually_duplicate_cutout(cand_path: Path, seen_paths: set[str], seen_dhashes: list[int], *, min_hamming: int = 10) -> bool:
    if os.path.realpath(str(cand_path)) in seen_paths:
        return True
    dh = cutout_dhash(cand_path)
    return bool(dh is not None and any(hamming_dist(dh, p) < min_hamming for p in seen_dhashes))


def dedup_cutout_paths(paths: list[Path], *, min_hamming: int = 10) -> list[Path]:
    out, seen_p, seen_d = [], set(), []
    for p in paths:
        if is_visually_duplicate_cutout(p, seen_p, seen_d, min_hamming=min_hamming):
            continue
        out.append(p)
        seen_p.add(os.path.realpath(str(p)))
        dh = cutout_dhash(p)
        if dh is not None:
            seen_d.append(dh)
    return out


def tokenize_semantic(text: str, *, include_bigrams: bool = True) -> list[str]:
    raw = str(text or "").lower()
    if not raw:
        return []
    toks: list[str] = []
    for m in re.finditer(r"[a-z][a-z0-9\-]{1,}", raw):
        w = m.group(0)
        if w not in STOPWORDS and not w.isdigit():
            toks.append(w)
            if "-" in w:
                toks.extend(p for p in w.split("-") if len(p) >= 2 and p not in STOPWORDS)
    if jieba is not None:
        for seg in re.findall(r"[\u4e00-\u9fff]+", raw):
            toks.extend(ws for w in jieba.cut(seg, HMM=False) if len(ws := w.strip()) >= 2 and ws not in STOPWORDS)
    if include_bigrams:
        for seg in re.findall(r"[\u4e00-\u9fff]{2,}", raw):
            toks.extend(seg[i : i + 2] for i in range(len(seg) - 1) if seg[i : i + 2] not in STOPWORDS)
    return toks


def expand_ontology_tokens(query_text: str) -> tuple[set[str], list[str]]:
    q_low = (query_text or "").lower()
    expanded: set[str] = set()
    matched: list[str] = []
    for trigs, targets in ONTOLOGY_CLUSTERS:
        hits = [t for t in trigs if t in q_low]
        if hits:
            matched.extend(hits[:2])
            expanded.update(tg.lower() for tg in targets)
    return expanded, matched


class SemanticCutoutRanker:
    """In-memory BM25-IDF + bilingual domain-ontology ranker for cutout asset selection."""

    def __init__(self, records: list[dict[str, Any]], *, dense_index_path: Path | None = None) -> None:
        self.records, self.n_docs = records, len(records)
        self._doc_tfs, self._doc_lens, self._hays, self._df = [], [], [], Counter()
        for rec in records:
            hay = str(rec.get("hay") or "").lower()
            tf = Counter(tokenize_semantic(hay, include_bigrams=True))
            self._hays.append(hay)
            self._doc_tfs.append(tf)
            self._doc_lens.append(sum(tf.values()))
            self._df.update(tf.keys())
        self._avgdl = (sum(self._doc_lens) / self.n_docs) if self.n_docs else 1.0
        self._dense_vecs: dict[str, Any] = {}
        if dense_index_path and dense_index_path.is_file():
            try:
                import numpy as np
                npz = np.load(str(dense_index_path), allow_pickle=False)
                self._dense_vecs = {str(aid): npz["vectors"][i] for i, aid in enumerate(npz["asset_ids"])}
            except Exception:
                self._dense_vecs = {}

    def _idf(self, term: str) -> float:
        df = self._df.get(term, 0)
        return 0.0 if (df <= 0 or self.n_docs <= 0) else math.log(1.0 + (self.n_docs - df + 0.5) / (df + 0.5))

    def rank(
        self, query_text: str, *, q_words: set[str] | None = None, avoid_ids: set[str] | None = None,
        anat_conflict_fn: Callable[[str, str], bool] | None = None,
        generic_badge_tokens: tuple[str, ...] = (), seed_offset: int = 0,
    ) -> list[dict[str, Any]]:
        q_low = (query_text or "").lower()
        q_toks = tokenize_semantic(q_low, include_bigrams=True) + [str(w).lower().strip() for w in (q_words or set()) if len(str(w).strip()) >= 2 and str(w).lower().strip() not in STOPWORDS]
        qc, (onto_tgs, onto_trigs), avoid_set = Counter(q_toks), expand_ontology_tokens(q_low), (avoid_ids or set())
        k1, b, out = 1.5, 0.75, []
        for idx, rec in enumerate(self.records):
            aid = str(rec.get("asset_id") or "")
            if not aid or aid in avoid_set or rec.get("is_exclusive_hero") or not is_record_cover_eligible(rec, verify_pixels=True):
                continue
            hay = self._hays[idx]
            if anat_conflict_fn is not None and anat_conflict_fn(q_low, hay):
                continue
            tf, denom = self._doc_tfs[idx], k1 * (1.0 - b + b * (self._doc_lens[idx] / max(1.0, self._avgdl)))
            bm25, m_terms = 0.0, []
            for qt, qf in qc.items():
                f = tf.get(qt, 0)
                if f > 0:
                    bm25 += self._idf(qt) * ((f * (k1 + 1.0)) / (f + denom)) * min(2.0, 1.0 + 0.25 * (qf - 1))
                    if len(m_terms) < 6 and qt not in m_terms:
                        m_terms.append(qt)
            o_hits = [tg for tg in onto_tgs if tg in hay or tg in aid.lower()]
            onto_sc = min(14.0, len(o_hits) * 3.4)
            adj = (-10.0 if generic_badge_tokens and any(t in aid for t in generic_badge_tokens) else 0.0) + (1.6 if "_hero" in aid and (bm25 + onto_sc) > 0 else 0.0)
            total = bm25 + onto_sc + adj
            out.append({
                "asset_id": aid, "path": rec["path"], "dhash": rec.get("dhash"),
                "is_generic_template": bool(rec.get("is_generic_template")), "score": round(total, 4),
                "raw_bm25": round(bm25, 4), "ontology_score": round(onto_sc, 4),
                "ontology_triggers": onto_trigs[:4], "matched_terms": (m_terms + [f"onto:{h}" for h in o_hits[:5]])[:8],
                "semantic_fit_0_1": round(0.0 if total <= 0.0 else min(1.0, total / 22.0), 3),
                "tie": (seed_offset + idx * 37) % 997,
            })
        pool = [r for r in out if not r["is_generic_template"]] or out
        pool.sort(key=lambda r: (-r["score"], r["tie"], r["asset_id"]))
        return pool


def select_cutouts_from_records(
    records: list[dict[str, Any]], *, nar_doc: dict[str, Any] | None = None,
    series_id: str = "", episode_id: str = "", series_title: str = "", xhs_title: str = "",
    full_title: str = "", ep_num: int = 1, curated_asset_ids: list[str] | None = None,
    avoid_asset_ids: set[str] | None = None, avoid_dhashes: set[int] | None = None,
    ranker: SemanticCutoutRanker | None = None,
    anat_conflict_fn: Callable[[str, str], bool] | None = anatomical_domain_conflict,
    allow_generic_curated: bool = False,
    generic_badge_tokens: tuple[str, ...] = ("_clinical_followup_instrument_", "_trio_card_", "triage_map", "red_flags", "four_limb_cuff_board"),
    use_semantic_ranker: bool = True,
) -> dict[str, Any]:
    """Select verified cutouts from normalized asset records (account-agnostic)."""
    if not records:
        return {"paths": [], "asset_ids": [], "semantic_fit_0_1": 0.0, "matched_terms": [], "mode": "empty"}
    rec_by_id = {r["asset_id"]: r for r in records}
    chosen, chosen_ids, seen_ids, seen_paths, seen_dh = [], [], set(), set(), []
    avoid_ids_set = {str(x).strip() for x in (avoid_asset_ids or set()) if str(x).strip()}
    avoid_dh_list = list(avoid_dhashes or set())
    nar_blob = " ".join(f"{b.get('title') or ''} {b.get('text') or ''}" for b in ((nar_doc or {}).get("beats") or [])[:6] if isinstance(b, dict))
    query_text = f"{series_id} {episode_id} {series_title} {xhs_title} {full_title} {nar_blob}".lower()

    def _cur_ok(cid: str) -> bool:
        cl = cid.lower()
        if not cid or cid not in rec_by_id or any(t in cl for t in ("articulated_rig", "_rig_", "fullbody", "sprite_sheet", "generic_clone")) or cl.startswith("rig_"):
            return False
        rec = rec_by_id[cid]
        if not is_record_cover_eligible(rec, verify_pixels=True):
            return False
        if not allow_generic_curated and (rec.get("is_generic_template") or any(cl.endswith(s) for s in GENERIC_TEMPLATE_ASSET_SUFFIXES) or any(t in cl for t in ("_clinical_followup_instrument_", "_treated_healthy_relieved_", "_untreated_pathology_state_"))):
            return False
        return not (anat_conflict_fn is not None and anat_conflict_fn(query_text, str(rec.get("hay") or cid)))

    def _try_add(aid: str, p: Path, *, allow_avoided: bool = False) -> bool:
        if aid in seen_ids or (not allow_avoided and aid in avoid_ids_set):
            return False
        dh = cutout_dhash(p)
        if not allow_avoided and dh is not None and any(hamming_dist(dh, ad) < 6 for ad in avoid_dh_list):
            return False
        if is_visually_duplicate_cutout(p, seen_paths, seen_dh, min_hamming=10):
            return False
        chosen.append(p); chosen_ids.append(aid); seen_ids.add(aid); seen_paths.add(os.path.realpath(str(p)))
        if dh is not None:
            seen_dh.append(dh)
        return True

    def _pick_curated(raw_ids: list[Any], label: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        valid = [cs for x in raw_ids if _cur_ok(cs := str(x or "").strip())]
        if not valid:
            return None, None
        for cid in valid:
            if _try_add(cid, rec_by_id[cid]["path"]) and len(chosen) >= 2:
                break
        if chosen:
            return {"paths": chosen, "asset_ids": chosen_ids, "semantic_fit_0_1": 1.0, "matched_terms": [label], "mode": "curated"}, None
        fb_p, fb_id, fb_sp, fb_sd = [], [], set(), []
        for cid in valid:
            p = rec_by_id[cid]["path"]
            if cid not in fb_id and not is_visually_duplicate_cutout(p, fb_sp, fb_sd, min_hamming=10):
                fb_p.append(p); fb_id.append(cid); fb_sp.add(os.path.realpath(str(p)))
                if (dh := cutout_dhash(p)) is not None:
                    fb_sd.append(dh)
                if len(fb_p) >= 2:
                    break
        return None, ({"paths": fb_p, "asset_ids": fb_id, "semantic_fit_0_1": 1.0, "matched_terms": [label], "mode": "curated"} if fb_p else None)

    avoided_fb: dict[str, Any] | None = None
    for raw_c, lbl in ((curated_asset_ids, "curated"), (((nar_doc or {}).get("curated_props") or (nar_doc or {}).get("curated_asset_ids")), "narration_curated")):
        if raw_c:
            hit, fb = _pick_curated(list(raw_c), lbl)
            if hit is not None:
                return hit
            avoided_fb = avoided_fb or fb

    q_words = {w for w in re.split(r"[^a-z0-9]+", f"{series_id} {episode_id}".lower()) if len(w) >= 3}
    seed_off = int(hashlib.md5(f"{series_id}:{episode_id}:{ep_num}".encode("utf-8")).hexdigest()[:6], 16)
    if use_semantic_ranker:
        eff_ranker = ranker or SemanticCutoutRanker(records)
        ranked = eff_ranker.rank(query_text, q_words=q_words, avoid_ids=avoid_ids_set | seen_ids, anat_conflict_fn=anat_conflict_fn, generic_badge_tokens=generic_badge_tokens, seed_offset=seed_off)
        top_fit, top_terms, used_pref = 0.0, [], {"_".join(s.split("_")[:2]) for s in seen_ids}
        for e in ranked:
            if e.get("dhash") is not None and any(hamming_dist(e["dhash"], ad) < 6 for ad in avoid_dh_list):
                continue
            pref = "_".join(e["asset_id"].split("_")[:2])
            if chosen and (e["score"] < 4.0 or pref in used_pref):
                continue
            if _try_add(e["asset_id"], e["path"]):
                used_pref.add(pref)
                if not top_terms:
                    top_fit, top_terms = float(e["semantic_fit_0_1"]), list(e["matched_terms"])
                if len(chosen) >= 2:
                    break
        if not chosen and avoided_fb is not None:
            return avoided_fb
        if not chosen and ranked:
            _try_add(ranked[0]["asset_id"], ranked[0]["path"], allow_avoided=True)
            top_fit, top_terms = float(ranked[0]["semantic_fit_0_1"]), list(ranked[0]["matched_terms"])
        if chosen and avoided_fb is not None and ranked and float(ranked[0]["score"]) < 4.0:
            return avoided_fb
        return {"paths": chosen, "asset_ids": chosen_ids, "semantic_fit_0_1": round(top_fit, 3), "matched_terms": top_terms, "mode": "semantic_bm25_ontology"}

    cjk_2g = {query_text[i : i + 2] for i in range(len(query_text) - 1) if "\u4e00" <= query_text[i] <= "\u9fff" and "\u4e00" <= query_text[i + 1] <= "\u9fff"}
    bespoke, fallback = [], []
    for idx, rec in enumerate(records):
        aid = rec["asset_id"]
        if aid in seen_ids or aid in avoid_ids_set or not is_record_cover_eligible(rec, verify_pixels=True) or (anat_conflict_fn and anat_conflict_fn(query_text, rec["hay"])):
            continue
        if rec.get("dhash") is not None and any(hamming_dist(rec["dhash"], ad) < 6 for ad in avoid_dh_list):
            continue
        sc = sum(4.0 for w in q_words if w in rec["hay"]) + sum(2.2 for bg in list(cjk_2g)[:64] if bg in rec["hay"]) - (12.0 if any(t in aid for t in generic_badge_tokens) else 0.0)
        (fallback if rec.get("is_generic_template") else bespoke).append((-sc, (seed_off + idx * 37) % 997, aid, rec["path"]))
    scored = sorted(bespoke or fallback)
    used_pref, top_sc = {"_".join(s.split("_")[:2]) for s in seen_ids}, 0.0
    for neg_sc, _tie, aid, p in scored:
        pref = "_".join(aid.split("_")[:2])
        if aid in seen_ids or (chosen and ((-neg_sc) < 4.4 or pref in used_pref)):
            continue
        if _try_add(aid, p):
            top_sc = -neg_sc if top_sc == 0.0 else top_sc
            used_pref.add(pref)
            if len(chosen) >= 2:
                break
    if not chosen and (scored or fallback):
        pick = scored[0] if scored else sorted(fallback)[0]
        chosen.append(pick[3]); chosen_ids.append(pick[2])
    return {"paths": chosen, "asset_ids": chosen_ids, "semantic_fit_0_1": round(min(1.0, max(0.0, top_sc / 20.0)), 3), "matched_terms": [], "mode": "legacy_2gram"}


def audit_cover_batch_quality(cover_paths: list[Path], *, min_median_dhash: int = 12, near_collision_thresh: int = 6, include_embeddings: bool = True) -> dict[str, Any]:
    """Audit pairwise dHash + optional perceptual embedding diversity across covers."""
    hashed = [(str(Path(p)), dh) for p in cover_paths if Path(p).is_file() and (dh := cutout_dhash(Path(p))) is not None]
    if not hashed:
        return {"ok": False, "count": 0, "error": "no_cover_files_found"}
    if len(hashed) < 2:
        return {"ok": True, "count": 1, "zeros": 0, "median": 64, "min": 64, "max": 64, "near_collisions": []}
    dists, near = [], []
    for i in range(len(hashed)):
        for j in range(i + 1, len(hashed)):
            d = hamming_dist(hashed[i][1], hashed[j][1])
            dists.append(d)
            if d < near_collision_thresh:
                near.append({"dhash_dist": d, "a": f"{Path(hashed[i][0]).parent.name}/{Path(hashed[i][0]).name}", "b": f"{Path(hashed[j][0]).parent.name}/{Path(hashed[j][0]).name}"})
    dists.sort()
    zeros, median_v = sum(d == 0 for d in dists), dists[len(dists) // 2]
    rep: dict[str, Any] = {"ok": zeros == 0 and median_v >= min_median_dhash, "count": len(hashed), "pairs": len(dists), "min": dists[0], "p10": dists[len(dists) // 10], "median": median_v, "max": dists[-1], "zeros": zeros, "min_median_dhash": min_median_dhash, "near_collisions": near[:20]}
    if include_embeddings and len(hashed) <= 48:
        try:
            from . import perceptual_embed as _cpe
            bk, vecs = _cpe.embed_images([Path(h[0]) for h in hashed], backend="auto")
            sims = sorted(_cpe.embed_cosine_sim(vecs[i], vecs[j]) for i in range(len(vecs)) for j in range(i + 1, len(vecs)) if vecs[i] and vecs[j])
            if sims:
                rep.update({"embed_backend": bk, "embed_median_sim": round(sims[len(sims) // 2], 4), "embed_max_sim": round(sims[-1], 4)})
        except Exception as exc:
            rep["embed_backend"] = f"skipped:{type(exc).__name__}"
    return rep
