#!/usr/bin/env python3
"""Pre-synthesis Chinese Medical Polyphone & Pronunciation Guard for Med Auto Cast.

Scans narration scripts before Stage 3 TTS synthesis (VoxCPM2 / IndexTTS / Edge TTS)
to flag high-frequency medical heteronyms (多音字) with their canonical clinical pinyin,
preventing embarrassing zero-shot TTS mispronunciations.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

# Canonical medical Mandarin pronunciation rules: phrase -> (expected_pinyin, common_wrong_reading_note)
MEDICAL_POLYPHONE_LEXICON: dict[str, tuple[str, str]] = {
    "血常规": ("xuè cháng guī", "书面医学词读 xuè，勿读 xiě"),
    "高血压": ("gāo xuè yā", "读 xuè，勿读 xiě"),
    "血糖": ("xuè táng", "读 xuè，勿读 xiě"),
    "血脂": ("xuè zhī", "读 xuè，勿读 xiě"),
    "血管": ("xuè guǎn", "读 xuè，勿读 xiě"),
    "血栓": ("xuè shuān", "读 xuè，勿读 xiě"),
    "便血": ("biàn xiě", "单字口语性排血常读 xiě 或按审音统读核定"),
    "咯血": ("kǎ xiě", "严禁读成 luò xuè！咯此处读 kǎ"),
    "冠状动脉": ("guān zhuàng dòng mài", "冠读阴平 guān，严禁读 guàn"),
    "冠脉": ("guān mài", "冠读阴平 guān（<冠脉|GUAN1 MAI4>），严禁读 guàn"),
    "冠心病": ("guān xīn bìng", "冠读阴平 guān，严禁读 guàn"),
    "肺栓塞": ("fèi shuān sè", "塞在栓塞/梗塞/鼻塞中读去声 sè，勿读 sāi"),
    "屏气": ("bǐng qì", "屏在屏气/屏息中读上声 bǐng（<屏气|BING3 QI4>），严禁读 píng"),
    "屏住呼吸": ("bǐng zhù hū xī", "屏读上声 bǐng，勿读 píng"),
    "综合征": ("zōng hé zhēng", "征读阴平 zhēng，且勿写作症"),
    "处方": ("chǔ fāng", "处读上声 chǔ，勿读 chù"),
    "处置": ("chǔ zhì", "处读上声 chǔ，勿读 chù"),
    "便秘": ("biàn bì", "秘在便秘中统读去声 bì（<便秘|BIAN4 BI4>），勿标 MI4"),
    "大腹便便": ("dà fù pián pián", "便便此处读 pián pián，勿读 biàn"),
    "尿频": ("niào pín", "临床统读 niào，非口语 suī"),
    "尿潴留": ("niào zhū liú", "潴读阴平 zhū（<尿潴留|NIAO4 ZHU1 LIU2>），勿读 chǔ"),
    "会阴": ("huì yīn", "会读去声 huì"),
    "枸橼酸": ("jǔ yuán suān", "枸读上声 jǔ，橼读阳平 yuán（<枸橼酸|JU3 YUAN2 SUAN1>），勿读 gǒu"),
    "焯水": ("chāo shuǐ", "焯读阴平 chāo（<焯水|CHAO1 SHUI3>），严禁读 zhuó"),
    "焯烫": ("chāo tàng", "焯读阴平 chāo，严禁读 zhuó"),
    "糖尿": ("táng niào", "读 niào"),
    "粘连": ("zhān lián", "医学粘连读阴平 zhān（<粘连|ZHAN1 LIAN2>），严禁读 nián"),
    "黏膜": ("nián mó", "读 nián mó"),
    "甲亢": ("jiǎ kàng", "亢读 kàng"),
    "调理": ("tiáo lǐ", "调读 tiáo，勿读 diào"),
    "心率": ("xīn lǜ", "率读 lǜ"),
    "发生率": ("fā shēng lǜ", "率读 lǜ"),
    "非甾体": ("fēi zāi tǐ", "甾读阴平 zāi（<非甾体|FEI1 ZAI1 TI3>），勿读 zī/zài"),
    "铋剂": ("bì jì", "铋读去声 bì（<铋剂|BI4 JI4>）"),
    "细菌": ("xì jūn", "菌读阴平 jūn，勿读 jùn"),
    "真菌": ("zhēn jūn", "菌读阴平 jūn，勿读 jùn"),
    "耐药菌": ("nài yào jūn", "菌读阴平 jūn（<耐药菌|NAI4 YAO4 JUN1>），勿读 jùn"),
    "创伤": ("chuāng shāng", "创读阴平 chuāng，勿读 chuàng"),
    "重创": ("zhòng chuāng", "创读阴平 chuāng"),
    "妊娠": ("rèn shēn", "妊读 rèn，娠读 shēn（勿读 chén）"),
    "泌乳素": ("mì rǔ sù", "泌读去声 mì（<泌乳素|MI4 RU3 SU4>），勿读 bì"),
    "瘙痒": ("sào yǎng", "瘙读去声 sào，勿读 sāo"),
    "痤疮": ("cuó chuāng", "痤读阳平 cuó，疮读阴平 chuāng"),
    "龋齿": ("qǔ chǐ", "龋读上声 qǔ，勿读 yǔ"),
    "睑板腺": ("jiǎn bǎn xiàn", "睑读 jiǎn，勿读 liǎn"),
    "踝关节": ("huái guān jié", "踝读 huái，勿读 guǒ"),
    "踝泵": ("huái bèng", "踝读阳平 huái（<踝泵|HUAI2 BENG4>），勿读 guǒ"),
    "腘窝": ("guó wō", "腘读阳平 guó（<腘窝|GUO2 WO1>），勿读 guō"),
    "椎间盘": ("zhuī jiān pán", "椎读阴平 zhuī（<椎间盘|ZHUI1 JIAN1 PAN2>），勿读 chuí"),
    "颈椎": ("jǐng zhuī", "颈读上声 jǐng，椎读阴平 zhuī"),
    "腰椎": ("yāo zhuī", "椎读阴平 zhuī"),
    "髓核": ("suǐ hé", "髓读上声 suǐ，核读阳平 hé"),
    "纤维环": ("xiān wéi huán", "纤读阴平 xiān，勿读 qiàn"),
    "半月板": ("bàn yuè bǎn", "板读上声 bǎn"),
    "交锁": ("jiāo suǒ", "锁读上声 suǒ"),
    "弹响": ("tán xiǎng", "弹此处读阳平 tán（<弹响|TAN2 XIANG3>），勿读 dàn"),
    "正骨": ("zhèng gǔ", "正读去声 zhèng，骨读上声 gǔ"),
    "伪影": ("wěi yǐng", "伪读上声 wěi（<伪影|WEI3 YING3>），勿读 wèi"),
    "造影剂": ("zào yǐng jì", "造读去声 zào"),
    "蛛网膜": ("zhū wǎng mó", "膜在解剖名词中读阳平 mó"),
    "腔隙": ("qiāng xì", "隙读去声 xì（<腔隙|QIANG1 XI4>）"),
    "子囊": ("zǐ náng", "囊读阳平 náng"),
    "脑萎缩": ("nǎo wěi suō", "萎读上声 wěi（<脑萎缩|NAO3 WEI3 SUO1>），勿读 wēi"),
    "潜伏": ("qián fú", "潜读阳平 qián（<潜伏|QIAN2 FU2>），勿读 qiǎn"),
    "假性": ("jiǎ xìng", "假读上声 jiǎ"),
    "代偿": ("dài cháng", "偿读阳平 cháng"),
    "转氨酶": ("zhuǎn ān méi", "转此处读上声 zhuǎn（<转氨酶|ZHUAN3 AN1 MEI2>），勿读 zhuàn"),
}


def scan_narration_polyphones(text: str) -> dict[str, Any]:
    hits: list[dict[str, Any]] = []
    lines = text.splitlines()
    for line_no, line in enumerate(lines, 1):
        for phrase, (pinyin, note) in MEDICAL_POLYPHONE_LEXICON.items():
            if phrase in line:
                hits.append(
                    {
                        "line": line_no,
                        "phrase": phrase,
                        "canonical_pinyin": pinyin,
                        "note": note,
                        "context": line.strip()[:120],
                    }
                )
    return {
        "schema": "med_autocast.polyphone_precheck.v1",
        "ok": True,
        "hit_count": len(hits),
        "unique_phrases": sorted({h["phrase"] for h in hits}),
        "hits": hits,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan medical narration script for high-risk Chinese polyphones")
    parser.add_argument("--script", required=True, type=Path, help="Path to narration text or markdown file")
    args = parser.parse_args(argv)
    rep = scan_narration_polyphones(args.script.read_text(encoding="utf-8"))
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
