#!/usr/bin/env python3
"""按 iptv-org 数据源刷新本地频道源。

数据来源: https://github.com/iptv-org/iptv (awesome-iptv 推荐列表)
    - streams/cn.m3u  中国大陆
    - streams/hk.m3u  香港
    - streams/tw.m3u  台湾
    - streams/mo.m3u  澳门

输出: config/local/iptv-org.txt
    每行 "频道名称,接口地址"，频道名称统一映射为 config/demo.txt 中的标准名，
    这样主程序做名称匹配时可以直接命中。
"""

import os
import re
import sys
import urllib.request
from collections import OrderedDict

BASE = "https://raw.githubusercontent.com/iptv-org/iptv/master/streams/{}.m3u"
LISTS = ("cn", "hk", "tw", "mo")
DEMO_PATH = os.path.join("config", "demo.txt")
ALIAS_PATH = os.path.join("config", "alias.txt")
OUT_DIR = os.path.join("config", "local")
OUT_PATH = os.path.join(OUT_DIR, "iptv-org.txt")
UA = "Mozilla/5.0 (compatible; iptv-api-source-refresh)"

# 分辨率/状态后缀，例如 "(1080p)" "(576i)" "[Geo-blocked]" "（高清）"
SUFFIX = re.compile(r"\s*(?:\((?:\d{3,4}[pi]|HD|SD|UHD|4K)\)|\[[^\]]*\]|（[^）]*）)\s*$", re.I)
EXTINF = re.compile(r"^#EXTINF:[^,]*,(?P<name>.+)$")

# iptv-org 里用英文/英文+中文混排的名字，映射到模板中文名
EXTRA_MAP = {
    # 央视频道
    "cctv1": "CCTV-1",
    "cetv1": "CETV-1",
    "cetv2": "CETV-2",
    "cetv-3": "CETV-3",
    # 卫视频道
    "anhui tv": "安徽卫视",
    "brtv 北京卫视": "北京卫视",
    "dragon tv international": "东方卫视",
    "hebei tv": "河北卫视",
    "hunan tv": "湖南卫视",
    "nei monggol tv": "内蒙古卫视",
    "qinghai tv": "青海卫视",
    "shenzhen satellite tv": "深圳卫视",
    "xizang tv chinese": "西藏卫视",
    "xinjiang tv 1": "新疆卫视",
    # 广东频道
    "guangzhou tv": "广州综合",
    "foshan news tv": "佛山综合",
    # 香港
    "jade": "翡翠台",
    "viutv": "ViuTV",
    "hoy tv": "HOY TV",
    "rthk tv 31": "港台電視31",
    "rthk tv 32": "港台電視32",
    "rthk tv 33": "港台電視33",
    "rthk tv 34": "港台電視34",
    # 台湾
    "cti variety": "中天綜合台",
    "ebc news": "東森新聞台",
    "set news": "三立新聞",
    "ftv": "民視",
    "cts": "華視",
    "cts news": "華視新聞",
    "tvbs asia": "TVBS Asia",
    "tvbs news": "TVBS新聞台",
    "台视": "台視",
    # 澳门
    "tdm ou mun macau ch. 91": "澳視澳門",
    "tdm info. macau": "澳門資訊",
    "tdm sports ch. 93": "澳門體育",
    "tdm entertainment ch. 95": "澳門綜藝",
    "lotus tv": "澳門蓮花衛視",
}


def strip_suffix(name):
    name = name.strip()
    while True:
        new = SUFFIX.sub("", name).strip()
        if new == name:
            return name
        name = new


ANY_TAIL = re.compile(r"\s*(?:\([^()]*\)|\[[^\]]*\]|（[^（）]*）)\s*$")


def base_name(name):
    """去掉所有尾部括号内容，例如 "CTi Variety (中天綜合台)" -> "CTi Variety"。"""
    name = strip_suffix(name)
    while True:
        new = ANY_TAIL.sub("", name).strip()
        if new == name:
            return name
        name = new


def load_demo_names():
    names = []
    with open(DEMO_PATH, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or line.endswith("#genre#") or ",#genre#" in line:
                continue
            name = re.split(r"[,，]", line)[0].strip()
            if name:
                names.append(name)
    return names


def load_alias():
    plain = {}
    patterns = []
    if not os.path.exists(ALIAS_PATH):
        return plain, patterns
    with open(ALIAS_PATH, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.split(",")]
            primary = parts[0]
            for alias in parts[1:]:
                if not alias:
                    continue
                if alias.startswith("re:"):
                    try:
                        patterns.append((primary, re.compile(alias[3:])))
                    except re.error:
                        continue
                else:
                    plain.setdefault(alias.lower(), primary)
    return plain, patterns


def normalize(name, plain, patterns):
    key = strip_suffix(name)
    hit = plain.get(key.lower())
    if hit:
        return hit
    for primary, pattern in patterns:
        try:
            if pattern.match(key):
                return primary
        except re.error:
            continue
    return key


def fetch_list(code):
    url = BASE.format(code)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as resp:
        text = resp.read().decode("utf-8", errors="ignore")
    entries = []
    pending = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            pending = None
            continue
        match = EXTINF.match(line)
        if match:
            pending = match.group("name").strip()
            continue
        if line.startswith("#"):
            continue
        if pending and line.lower().startswith(("http://", "https://", "rtmp://", "rtsp://")):
            entries.append((pending, line))
        pending = None
    return entries


def main():
    demo = load_demo_names()
    demo_set = set(demo)
    order = {name: index for index, name in enumerate(demo)}
    plain, patterns = load_alias()

    collected = OrderedDict()
    stats = {}
    for code in LISTS:
        try:
            entries = fetch_list(code)
        except Exception as exc:  # 单个列表失败不影响整体
            print(f"[warn] {code} 拉取失败: {exc}", file=sys.stderr)
            continue
        matched = 0
        for raw_name, url in entries:
            target = normalize(raw_name, plain, patterns)
            if target not in demo_set:
                target = EXTRA_MAP.get(base_name(raw_name).lower(), target)
            if target not in demo_set:
                base = base_name(raw_name)
                if base != strip_suffix(raw_name):
                    target = normalize(base, plain, patterns)
            if target not in demo_set:
                continue
            collected.setdefault(target, [])
            if url not in collected[target]:
                collected[target].append(url)
                matched += 1
        stats[code] = (len(entries), matched)

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        f.write("# 由 scripts/fetch_iptv_org.py 自动生成，数据来源 https://github.com/iptv-org/iptv\n")
        for name in sorted(collected, key=lambda n: order.get(n, 9999)):
            for url in collected[name]:
                f.write(f"{name},{url}\n")

    total = sum(len(v) for v in collected.values())
    print("iptv-org 源刷新完成")
    for code, (raw, matched) in stats.items():
        print(f"  {code}: 原始 {raw} 条, 命中 {matched} 条")
    print(f"  命中频道 {len(collected)} 个, 源 {total} 条 -> {OUT_PATH}")


if __name__ == "__main__":
    main()
