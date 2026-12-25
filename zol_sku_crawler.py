# -*- coding: utf-8 -*-
"""中关村在线（ZOL）数码产品 SKU 采集器（列表页，48 条/页，标题/价格/图/链接，不采评论）。"""
import argparse
import csv
import json
import os
import re
import sys
import time
from datetime import datetime

import requests
from bs4 import BeautifulSoup

CATEGORIES = [
    ("手机", "cell_phone_index", "subcate57"),
    ("笔记本", "notebook_index", "subcate16"),
    ("数码相机", "digital_camera_index", "subcate15"),
]
BASE = "https://detail.zol.com.cn"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
NA = "NA"
FIELDS = [
    "platform", "record_id", "crawl_time", "product_url", "spu_id", "sku_id", "category",
    "product_title", "price", "original_price", "product_attrs", "sku_desc", "spu_desc",
    "sku_image_urls", "spu_image_urls", "sku_review_count", "spu_review_count",
    "shop_id", "shop_name", "ship_from", "shop_star",
    "review_id", "review_text", "review_date", "review_time", "review_like_count",
    "review_dislike_count", "review_rating", "review_image_urls", "appended_text", "merchant_reply",
    "user_id", "user_nick", "user_level", "reviewer_location",
    "image_flags", "truth_label", "extra_json",
]


def parse_price(text):
    """从“￥3999”或“暂无报价”里提取正数价格，取不到返回 NA。"""
    m = re.search(r"\d+(?:\.\d+)?", str(text or "").replace(",", ""))
    if not m:
        return NA
    val = float(m.group(0))
    return ("%g" % val) if val > 0 else NA


def parse_list_page(html, category, crawl_time, list_url):
    """解析一页 ZOL 列表，返回该页 SKU 行列表。"""
    soup = BeautifulSoup(html, "lxml")
    rows = []
    for li in soup.select("li[data-follow-id]"):
        a_title = li.select_one("h3 a")
        a_pic = li.select_one("a.pic")
        if not a_title or not a_pic:
            continue
        href = str(a_pic.get("href") or "")
        m = re.search(r"index(\d+)\.shtml", href)
        if not m:
            continue
        pid = m.group(1)
        title = str(a_title.get("title") or a_title.get_text(strip=True)).strip()
        price_el = li.select_one(".price .price-type") or li.select_one(".price-type")
        price = parse_price(price_el.get_text(strip=True) if price_el else "")
        img_el = li.select_one("img")
        img = ""
        if img_el is not None:
            img = str(img_el.get(".src") or img_el.get("src") or "")
        img = ("https:" + img) if img.startswith("//") else img
        comment_num = ""
        cn = li.select_one(".comment-num")
        if cn is not None:
            comment_num = cn.get_text(strip=True)
        if not title:
            continue
        if price == NA or not img:
            continue  # 三核心字段（标题/价格/商品图）缺一即跳过
        row = {k: NA for k in FIELDS}
        row.update({
            "platform": "zol",
            "record_id": "zol_sku_%s" % pid,
            "crawl_time": crawl_time,
            "product_url": "https://detail.zol.com.cn" + href,
            "spu_id": pid,
            "sku_id": pid,
            "category": category,
            "product_title": title,
            "price": price,
            "sku_image_urls": json.dumps([img], ensure_ascii=False),
            "spu_image_urls": json.dumps([img], ensure_ascii=False),
            "truth_label": NA,
            "extra_json": json.dumps({
                "source": "zol_product_list", "zol_id": li.get("data-follow-id"),
                "zol_comment_count_text": comment_num, "list_url": list_url,
                "category_group": "数码",
            }, ensure_ascii=False),
        })
        rows.append(row)
    return rows


def load_ids(path):
    """读取 --resume 已有 CSV 的 spu_id。"""
    if not path or not os.path.exists(path):
        return set()
    with open(path, encoding="utf-8-sig") as f:
        return {r.get("spu_id") for r in csv.DictReader(f) if r.get("spu_id")}


def save_csv(path, rows):
    """写出 38 列 UTF-8-SIG CSV。"""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description="ZOL 数码产品 SKU 采集（列表页）")
    ap.add_argument("--pages", type=int, default=30, help="每个类目抓多少页（48 条/页）")
    ap.add_argument("--limit", type=int, default=5000)
    ap.add_argument("--sleep", type=float, default=1.5)
    ap.add_argument("--out", default="zol_sku.csv")
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()

    seen = load_ids(args.out) if args.resume else set()
    rows = []
    if seen and os.path.exists(args.out):
        with open(args.out, encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
    s = requests.Session()
    s.trust_env = False
    s.headers.update({"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"})
    crawl_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        for cat_name, idx, sub in CATEGORIES:
            for page in range(1, args.pages + 1):
                if len(rows) >= args.limit:
                    break
                url = "%s/%s/%s_list_%d.html" % (BASE, idx, sub, page)
                try:
                    r = s.get(url, timeout=20)
                except Exception as e:
                    print("NET_ERR", url, type(e).__name__, str(e)[:80], flush=True)
                    time.sleep(5)
                    continue
                if r.status_code != 200:
                    print("HTTP", r.status_code, url, flush=True)
                    break
                r.encoding = "gbk" if r.encoding in (None, "ISO-8859-1") else r.encoding
                page_rows = parse_list_page(r.text, cat_name, crawl_time, url)
                added = 0
                for row in page_rows:
                    if row["spu_id"] in seen:
                        continue
                    seen.add(row["spu_id"])
                    rows.append(row)
                    added += 1
                    if len(rows) >= args.limit:
                        break
                print("CAT %s p%d parsed=%d added=%d total=%d" % (cat_name, page, len(page_rows), added, len(rows)), flush=True)
                if not page_rows:
                    break
                time.sleep(max(args.sleep, 1.0))
            if len(rows) >= args.limit:
                break
    except KeyboardInterrupt:
        pass
    save_csv(args.out, rows)
    print("DONE SKU", len(rows), "->", args.out, flush=True)
    return 0 if len(rows) >= args.limit else 3


if __name__ == "__main__":
    sys.exit(main())
