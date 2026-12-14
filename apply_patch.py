"""一次性补丁脚本：启用每日自动更新、刷新 iptv-org 源、补充港澳台频道模板。"""
import os

DEMO_BLOCK = """🇭🇰港澳台频道,#genre#
翡翠台
ViuTV
HOY TV
凤凰中文
凤凰资讯
凤凰香港
港台電視31
港台電視32
港台電視33
港台電視34
中天綜合台
東森新聞台
三立新聞
民視
台視
華視
華視新聞
TVBS Asia
TVBS新聞台
澳視澳門
澳門資訊
澳門體育
澳門綜藝
澳門蓮花衛視
"""


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def write(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def patch_workflow():
    path = ".github/workflows/main.yml"
    text = read(path)
    text = text.replace("name: Generate playlist manually", "name: Generate playlist daily")
    if "schedule:" not in text:
        text = text.replace(
            "on:\n  workflow_dispatch:",
            "on:\n  workflow_dispatch:\n  schedule:\n"
            "    # 每天 16:30 UTC（北京时间 00:30）自动更新\n"
            "    - cron: '30 16 * * *'",
        )
    if "Refresh iptv-org sources" not in text:
        text = text.replace(
            "      - name: Configure GitHub Pages",
            "      - name: Refresh iptv-org sources\n"
            "        run: python3 scripts/fetch_iptv_org.py\n\n"
            "      - name: Configure GitHub Pages",
            1,
        )
    write(path, text)


def patch_config():
    path = "config/config.ini"
    text = read(path)
    text = text.replace("open_filter_resolution = True", "open_filter_resolution = False")
    text = text.replace("output_urls_limit = 5", "output_urls_limit = 8")
    write(path, text)


def patch_demo():
    path = "config/demo.txt"
    text = read(path).rstrip("\n")
    if "港澳台频道" in text:
        return
    write(path, text + "\n\n" + DEMO_BLOCK)


if __name__ == "__main__":
    patch_workflow()
    patch_config()
    patch_demo()
    print("patched")
