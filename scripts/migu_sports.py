#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
咪咕赛事频道生成器：把「体育-昨天 / 体育-今天 / 体育-明天」写成本地源文件，
供 Guovin/iptv-api 的 config/local/ 目录直接合并进 result.txt / result.m3u。

数据链路（与 akiralereal/iptv 的 updatePE 一致）：
  1. 赛事列表   http://v0-sc.miguvideo.com/vms-match/v6/staticcache/basic/match-list/normal-match-list/0/all/default/1/miguvideo
  2. 赛事详情   https://vms-sc.miguvideo.com/vms-match/v6/staticcache/basic/basic-data/<mgdbId>/miguvideo
  3. 已结束回放 http://app-sc.miguvideo.com/vms-match/v5/staticcache/basic/all-view-list/<mgdbId>/2/miguvideo
  4. 节目取流   https://play.miguvideo.com/playurl/v1/play/playurl?sign=...&contId=<pID>&...
     —— 返回的 url 还要补一段 ddCalcu 校验串，否则 CDN 直接回 HTTP 661。

用法：
  python3 migu_sports.py --out config/local                 # 生成到 iptv-api 的本地源目录
  python3 migu_sports.py --out ./out --dry-run              # 只列频道名、不取流（快速看当天有什么）
  MIGU_USERID=xx MIGU_TOKEN=yy python3 migu_sports.py ...   # 带咪咕账号取流（版权场次必需）

认证说明：英超 / NBA / CBA 等版权场次，游客只拿得到「由于版权原因，请登录后观看」，
脚本会把这些条目跳过并计入 failed；已结束比赛的回放游客只给 6 分钟试看。
"""

import argparse
import concurrent.futures as futures
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

MATCH_LIST_URL = (
    "http://v0-sc.miguvideo.com/vms-match/v6/staticcache/basic/match-list/"
    "normal-match-list/0/all/default/1/miguvideo"
)
BASIC_DATA_URL = "https://vms-sc.miguvideo.com/vms-match/v6/staticcache/basic/basic-data/{}/miguvideo"
REPLAY_URL = "http://app-sc.miguvideo.com/vms-match/v5/staticcache/basic/all-view-list/{}/2/miguvideo"
PLAYURL_URL = "https://play.miguvideo.com/playurl/v1/play/playurl"

APP_VERSION = "26000370"
SIGN_SUFFIX = "3ce941cc3cbc40528bfd1c64f9fdf6c0migu0123"
SALT = 1230024
DD_KEYS = "cdabyzwxkl"          # 咪咕 android 端 ddCalcu 字母表
DD_SUFFIX = "&sv=10004&ct=android"
CST = timezone(timedelta(hours=8))

REPLAY_SKIP = re.compile(r".*集锦|训练.*")
REPLAY_KEEP = re.compile(r".*回放|赛.*")

# 强制不走 http_proxy/https_proxy：在自建 runner 上挂代理连 GitHub 时，
# 咪咕请求如果也走代理，出口 IP 变成境外，会被 CDN 判 COPYRIGHT_AREA_INVALID。
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

UA = "okhttp/4.9.0"
HEADERS_COMMON = {
    "AppVersion": "2600037000",   # 必须用长版本号，否则回 WUDALIANSAI_FUFEI_VERSION_UPGRADE
    "TerminalId": "android",
    "X-UP-CLIENT-CHANNEL-ID": "2600037000-99000-200300220100002",
    "User-Agent": UA,
}


# ---------------------------------------------------------------- 网络

def fetch_json(url, headers=None, timeout=20, retries=2):
    last = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers=headers or HEADERS_COMMON)
        try:
            with _OPENER.open(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "ignore"))
        except Exception as exc:                     # 网络抖动 / 风控 / 非 JSON
            last = exc
            if attempt < retries:
                time.sleep(0.6 * (attempt + 1))
    raise last if last else RuntimeError("unknown fetch error")


def md5_hex(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def playurl_sign(timestamp, pid):
    return md5_hex(md5_hex(timestamp + pid + APP_VERSION) + SIGN_SUFFIX)


def ddcalcu(pu_data, pid, rate, user_id=""):
    """复现 extractors/migu/ddCalcuURL.js 的 android 分支。"""
    words = ["v", "a", "0", "a"]
    if str(rate) == "2":
        words[0] = "v"
    if user_id:
        # 与 JS 行为对齐：短 id 用 e，其余按 id 第 8 位选字母
        if 3 < len(user_id) <= 8:
            words[0] = "e"
        else:
            ch = user_id[7] if len(user_id) > 7 else ""
            words[0] = DD_KEYS[int(ch)] if ch.isdigit() else "e"
    today = datetime.now(CST).strftime("%Y%m%d")
    out = []
    half = len(pu_data) // 2
    for i in range(half):
        out.append(pu_data[len(pu_data) - 1 - i])
        out.append(pu_data[i])
        if i == 1:
            out.append(words[0])
        elif i == 2:
            out.append(DD_KEYS[int(today[0])])
        elif i == 3:
            out.append(DD_KEYS[int(pid[6])])
        elif i == 4:
            out.append(words[3])
    return "".join(out)


def resolve_stream(pid, rate, user_id="", token="", timeout=20):
    """pID -> 可直接播放的 m3u8 地址；失败返回 (None, 原因)。"""
    ts = str(int(time.time() * 1000))
    url = (
        "{}?sign={}&rateType={}&contId={}&timestamp={}&salt={}"
        "&flvEnable=true&super4k=true".format(
            PLAYURL_URL, playurl_sign(ts, pid), rate, pid, ts, SALT
        )
    )
    headers = dict(HEADERS_COMMON)
    if user_id and token:
        headers["UserId"] = user_id
        headers["UserToken"] = token
    try:
        data = fetch_json(url, headers=headers, timeout=timeout, retries=1)
    except Exception as exc:
        return None, "接口异常 {}".format(exc.__class__.__name__)

    info = ((data or {}).get("body") or {}).get("urlInfo") or {}
    raw = info.get("url") or ""
    rid = data.get("rid")
    if not raw:
        msg = (data or {}).get("message") or rid or "无地址"
        return None, "{} {}".format(rid, msg).strip()

    match = re.search(r"&puData=([^&]+)", raw)
    if not match:
        return None, "无 puData"
    extra = "&ddCalcu={}{}".format(ddcalcu(match.group(1), pid, rate, user_id), DD_SUFFIX)
    trial = int(info.get("trySeeDuration") or 0)
    return raw + extra, ("试看{}秒".format(trial) if trial else "")


# ---------------------------------------------------------------- 组数据

def relative_label(date_str, today_str):
    if date_str == today_str:
        return "今天"
    if date_str == (datetime.strptime(today_str, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d"):
        return "昨天"
    if date_str == (datetime.strptime(today_str, "%Y%m%d") + timedelta(days=1)).strftime("%Y%m%d"):
        return "明天"
    return None


def collect(hours_trace):
    """返回 [(group_label, name, pid)]，顺序与源站一致。"""
    data = fetch_json(MATCH_LIST_URL)
    body = data.get("body") or {}
    days = body.get("days") or []
    match_map = body.get("matchList") or {}
    now_cst = datetime.now(CST)
    today = now_cst.date()
    today_str = today.strftime("%Y%m%d")
    now_ms = int(time.time() * 1000)

    order = ["昨天", "今天", "明天"]
    bucket = {label: [] for label in order}

    for day in days:
        label = relative_label(day, today_str)
        if label is None:
            continue
        for match in match_map.get(day) or []:
            mgdb = match.get("mgdbId")
            if not mgdb:
                continue
            comp = (match.get("competitionName") or "").strip()
            teams = match.get("confrontTeams") or []
            pk = match.get("pkInfoTitle") or ""
            if len(teams) >= 2:
                pk = "{}VS{}".format((teams[0] or {}).get("name", ""), (teams[1] or {}).get("name", ""))
            pk = pk.strip()
            try:
                detail = (fetch_json(BASIC_DATA_URL.format(mgdb), retries=1) or {}).get("body") or {}
            except Exception:
                hours_trace["detail_fail"] += 1
                continue
            if not detail:
                hours_trace["detail_empty"] += 1
                continue

            if int(detail.get("endTime") or 0) < now_ms:
                # 已结束：走回放
                try:
                    replay_body = (fetch_json(REPLAY_URL.format(mgdb), retries=1) or {}).get("body")
                except Exception:
                    replay_body = None
                replay_list = None
                if isinstance(replay_body, dict) and isinstance(replay_body.get("replayList"), list):
                    replay_list = replay_body["replayList"]
                elif isinstance((detail.get("multiPlayList") or {}).get("replayList"), list):
                    replay_list = detail["multiPlayList"]["replayList"]
                if replay_list is None:
                    hours_trace["no_replay"] += 1
                    continue
                time_str = ""
                pre = (detail.get("multiPlayList") or {}).get("preList") or []
                if pre and pre[-1].get("startTimeStr"):
                    time_str = pre[-1]["startTimeStr"][11:16]
                elif len(str(detail.get("keyword") or "")) >= 7:
                    time_str = str(detail["keyword"])[7:]
                for item in replay_list:
                    name = item.get("name") or ""
                    if REPLAY_SKIP.match(name):
                        continue
                    if not REPLAY_KEEP.match(name):
                        continue
                    if not item.get("pID"):
                        continue
                    full = "{} {} {} {}".format(comp, pk, name, time_str).replace("  ", " ").strip()
                    bucket[label].append((full, item["pID"]))
            else:
                # 未结束：走直播
                for item in (detail.get("multiPlayList") or {}).get("liveList") or []:
                    name = item.get("name") or ""
                    start = item.get("startTimeStr")
                    if REPLAY_SKIP.match(name) or not start or not item.get("pID"):
                        continue
                    full = "{} {} {} {}".format(comp, pk, name, start[11:16]).replace("  ", " ").strip()
                    bucket[label].append((full, item["pID"]))
    return bucket, order


# ---------------------------------------------------------------- 输出

def write_outputs(bucket, order, out_dir, prefix, rate, user_id, token, workers, dry_run,
                  ua_header):
    os.makedirs(out_dir, exist_ok=True)
    stats = {}
    entries = []      # (label, name, url)
    fail_reasons = {}
    trial_count = 0

    for label in order:
        stats[label] = {"found": len(bucket[label]), "ok": 0, "failed": 0}

    if dry_run:
        for label in order:
            for name, pid in bucket[label]:
                entries.append((label, name, "http://<取流地址>/" + pid))
                stats[label]["ok"] += 1
    else:
        jobs = []
        for label in order:
            for name, pid in bucket[label]:
                jobs.append((label, name, pid))

        def work(job):
            label, name, pid = job
            url, note = resolve_stream(pid, rate, user_id, token)
            return label, name, url, note

        with futures.ThreadPoolExecutor(max_workers=workers) as pool:
            for label, name, url, note in pool.map(work, jobs):
                if url:
                    entries.append((label, name, url))
                    stats[label]["ok"] += 1
                    if note and note.startswith("试看"):
                        stats[label]["trial"] = stats[label].get("trial", 0) + 1
                else:
                    stats[label]["failed"] += 1
                    key = re.sub(r"\s+", " ", note or "未知").strip()
                    fail_reasons[key] = fail_reasons.get(key, 0) + 1
                    if url is None and "请登录" in key:
                        pass

    # txt：分组名,#genre#  → 频道名,地址
    txt_lines = []
    m3u_lines = ["#EXTM3U"]
    for label in order:
        group = "{}{}".format(prefix, label)
        rows = [(n, u) for (lb, n, u) in entries if lb == label]
        if not rows:
            continue
        txt_lines.append("{},#genre#".format(group))
        for name, url in rows:
            txt_lines.append("{},{}".format(name, url))
            m3u_lines.append(
                '#EXTINF:-1 tvg-id="{}" tvg-name="{}" group-title="{}",{}'.format(
                    name, name, group, name
                )
            )
            if ua_header:
                m3u_lines.append("#EXTVLCOPT:http-user-agent={}".format(UA))
            m3u_lines.append(url)

    txt_path = os.path.join(out_dir, "migu-sports.txt")
    m3u_path = os.path.join(out_dir, "migu-sports.m3u")
    with open(txt_path, "w", encoding="utf-8") as fp:
        fp.write("\n".join(txt_lines) + ("\n" if txt_lines else ""))
    with open(m3u_path, "w", encoding="utf-8") as fp:
        fp.write("\n".join(m3u_lines) + "\n")

    return txt_path, m3u_path, stats, fail_reasons


def _strip_existing_txt(lines, prefix):
    """去掉上一次合并进来的同前缀分组（按 #genre# 分组头整块切），保证重复执行不叠加。"""
    out, skipping = [], False
    for line in lines:
        stripped = line.strip()
        if stripped.endswith(",#genre#"):
            group = stripped[:-len(",#genre#")]
            skipping = group.startswith(prefix)
            if skipping:
                continue
        if skipping:
            continue
        out.append(line)
    return out


def _strip_existing_m3u(lines, prefix):
    out, skipping = [], False
    for line in lines:
        if line.startswith("#EXTINF"):
            skipping = 'group-title="{}'.format(prefix) in line
            if skipping:
                continue
        elif line.startswith("#"):
            pass
        elif skipping:
            continue          # 被丢掉条目对应的地址行
        out.append(line)
    return out


def merge_into(paths, txt_path, m3u_path, prefix="体育-", m3u=True):
    """把生成的分组插到已生成的 result.txt / result.m3u 最前面（可重复执行）。

    iptv-api 的 config/local 是按「频道名」合并的，不认 #genre# 分组；
    想把三个分组原样保留，只能在它生成完 result 之后做这一步。
    """
    for path in paths:
        if not os.path.isfile(path):
            continue
        is_m3u = path.lower().endswith((".m3u", ".m3u8"))
        src = m3u_path if is_m3u else txt_path
        with open(path, "r", encoding="utf-8", errors="ignore") as fp:
            lines = fp.read().splitlines()
        with open(src, "r", encoding="utf-8") as fp:
            block = fp.read().splitlines()
        block = [ln for ln in block if ln.strip() != "#EXTM3U"]

        if is_m3u:
            base = _strip_existing_m3u(lines, prefix)
            if base and base[0].strip() == "#EXTM3U":
                merged = [base[0]] + block + base[1:]
            else:
                merged = ["#EXTM3U"] + block + base
        else:
            merged = block + _strip_existing_txt(lines, prefix)

        with open(path, "w", encoding="utf-8") as fp:
            fp.write("\n".join(merged).rstrip("\n") + "\n")
        print("[merge] {} <- 前置 {} 条（{} 分组）".format(path, len(block), prefix))


def main():
    ap = argparse.ArgumentParser(description="生成咪咕「体育-昨天/今天/明天」频道（供 iptv-api 合并）")
    ap.add_argument("--out", default="config/local", help="输出目录，默认 iptv-api 的 config/local")
    ap.add_argument("--prefix", default="体育-", help="分组前缀，默认 体育-")
    ap.add_argument("--rate", type=int, default=3, help="清晰度：2 标清 / 3 高清720 / 4 蓝光1080 / 7 原画 / 9 4K")
    ap.add_argument("--workers", type=int, default=8, help="取流并发数，默认 8")
    ap.add_argument("--dry-run", action="store_true", help="只列频道、不取流")
    ap.add_argument("--no-fetch", action="store_true", help="不取流，只把 --out 里已有的分组合并进 result")
    ap.add_argument("--ua-header", action="store_true", help="m3u 每条加 #EXTVLCOPT UA")
    ap.add_argument("--merge", nargs="*", default=None, help="追加到指定 result.txt / result.m3u")
    args = ap.parse_args()

    if args.no_fetch:
        txt_path = os.path.join(args.out, "migu-sports.txt")
        m3u_path = os.path.join(args.out, "migu-sports.m3u")
        if not (os.path.isfile(txt_path) and os.path.isfile(m3u_path)):
            print("[fatal] --no-fetch 需要 {} 下已有 migu-sports.txt/.m3u".format(args.out), file=sys.stderr)
            return 2
        with open(txt_path, "r", encoding="utf-8") as fp:
            count = sum(1 for ln in fp if ln.strip() and not ln.strip().endswith(",#genre#"))
        print("[migu] --no-fetch：直接复用 {} 条体育条目（{}）".format(count, args.out))
        if args.merge:
            merge_into(args.merge, txt_path, m3u_path, prefix=args.prefix)
        return 0

    user_id = os.environ.get("MIGU_USERID", "").strip()
    token = os.environ.get("MIGU_TOKEN", "").strip()
    trace = {"detail_fail": 0, "detail_empty": 0, "no_replay": 0}

    started = time.time()
    try:
        bucket, order = collect(trace)
    except Exception as exc:
        print("[fatal] 赛事列表获取失败：{}".format(exc), file=sys.stderr)
        return 2

    txt_path, m3u_path, stats, fails = write_outputs(
        bucket, order, args.out, args.prefix, args.rate, user_id, token,
        args.workers, args.dry_run, args.ua_header,
    )

    print("[migu] 账号：{}｜清晰度：{}｜耗时 {:.1f}s".format(
        "已配置" if (user_id and token) else "游客", args.rate, time.time() - started))
    for label in order:
        s = stats[label]
        print("[migu] {}{}：赛事 {} 条 → 输出 {} 条，失败 {} 条".format(
            args.prefix, label, s["found"], s["ok"], s["failed"]))
    if trace["no_replay"]:
        print("[migu] 无回放数据的场次：{}".format(trace["no_replay"]))
    if trace["detail_fail"] or trace["detail_empty"]:
        print("[migu] 详情接口失败 {} / 空响应 {}".format(trace["detail_fail"], trace["detail_empty"]))
    for reason, count in sorted(fails.items(), key=lambda kv: -kv[1])[:8]:
        print("[migu] 失败原因 x{}：{}".format(count, reason))
    trial_total = sum(s.get("trial", 0) for s in stats.values())
    if trial_total:
        print("[migu] 其中 {} 条是游客试看（约 6 分钟即断，需配 MIGU_USERID/MIGU_TOKEN 才是完整回放）".format(trial_total))
    print("[migu] 已写出 {} / {}".format(txt_path, m3u_path))

    if args.merge:
        merge_into(args.merge, txt_path, m3u_path, prefix=args.prefix)
    return 0


if __name__ == "__main__":
    sys.exit(main())
