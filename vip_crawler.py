#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""唯品会真实评论采集器（公开 JSONP 接口方案，已跑通 100 条）。

统一输出 24 列（与 dangdang_crawler.py / taobao_crawler.py 完全一致），
取不到的一律 "NA"；平台独有字段放入 extra_json。

链路（2026-12-24 实测跑通：120 pid 搜索 + 100 条唯一评论 / 2 商品 / 8 请求）：
 1) 搜索接口 https://mapi.vip.com/vips-mobile/rest/shopping/pc/search/product/rank
    -> 真实 pid 列表（callback=getMerchandiseDroplets1）
 2) 评论接口 https://mapi.vip.com/vips-mobile/rest/content/reputation/queryBySpuId_for_pc
    -> data[] 每项含 reputation / reputationProduct / reputationUser
    实测 19/30 列 100% 填充，review_rating 99/100
 3) 参考来源：CSDN《爬取唯品会商品评论》queryBySpuId_for_pc、
    《Python 电商数据爬取与可视化分析实战》pc/search/product/rank 参数

登录态（可选）：--state 指向 Playwright storage_state JSON，用于取 mars_cid
与 PASSPORT_ACCESS_TOKEN。接口本身为公开 JSONP，不提供 state 也能尝试匿名调用；
不保存任何凭证，不读取浏览器 Profile。

安全速率（严禁提速）：
  固定 time.sleep(1.2) + 单线程顺序；实测 8 请求得 100 条。
  不并发、不压测、不缩短 sleep、不绕过 TFS 风控（遇 Forbidden by TFS 即停止）。

用法：
  python vip_crawler.py --limit 100 --keyword 连衣裙
  python vip_crawler.py --state /path/login_live_state.json --limit 200 --out vip.csv
"""
import os
import sys
import json
import time
import csv
import re
import hashlib
import datetime
import argparse

import requests

SEARCH_URL = "https://mapi.vip.com/vips-mobile/rest/shopping/pc/search/product/rank"
COMMENT_URL = "https://mapi.vip.com/vips-mobile/rest/content/reputation/queryBySpuId_for_pc"
API_KEY = "70f71280d5d547b2a7bb370a529aeea1"
SLEEP = 1.2
NA = "NA"
SALT = "ec_fake_info_2026"

FIELDS = [
    "platform", "record_id", "crawl_time",
    "shop_id", "shop_name", "ship_from", "shop_star",
    "sku_review_count", "spu_review_count", "price", "category",
    "sku_image_urls", "spu_image_urls", "sku_desc", "spu_desc",
    "review_id", "user_id", "review_date", "review_text",
    "review_like_count", "review_dislike_count", "review_time",
    "truth_label", "extra_json",
]

RATING = {"VERY_SATISFIED": 5, "SATISFIED": 4, "NORMAL": 3,
          "UNSATISFIED": 2, "DISSATISFIED": 2,
          "VERY_UNSATISFIED": 1, "VERY_DISSATISFIED": 1}


def norm_price(v):
    """统一价格口径：仅保留数字，便于三平台合并。"""
    if v in (NA, None, "", [], {}):
        return NA
    s = re.sub(r"[^\d.]", "", str(v))
    return s if s else NA

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Referer": "https://detail.vip.com/",
    "Accept": "*/*",
}
PROXIES = {"http": None, "https": None}  # 国内直连


class TfsBlocked(RuntimeError):
    """命中 Forbidden by TFS，按约束立即停止。"""


def load_cookies(path):
    if not path or not os.path.exists(path):
        return {}
    st = json.load(open(path, encoding="utf-8"))
    return {c["name"]: c["value"] for c in st.get("cookies", [])
            if "vip.com" in c.get("domain", "")}


def get_jsonp(s, url, params, cb, cookies):
    r = s.get(url, params=params, headers=HEADERS, cookies=cookies,
              timeout=25, proxies=PROXIES)
    t = r.text.strip()
    if "Forbidden by TFS" in t:
        raise TfsBlocked("Forbidden by TFS（code 11000），立即停止，不绕过风控。")
    if t.startswith(cb + "("):
        t = t[len(cb) + 1:]
        if t.endswith(")"):
            t = t[:-1]
        if t.endswith(";"):
            t = t[:-1]
    return json.loads(t)


def search_pids(s, cookies, keyword="连衣裙", page_offset=0, batch=120):
    p = {
        "callback": "getMerchandiseDroplets1", "app_name": "shop_pc",
        "warehouse": "VIP_NH", "fdc_area_id": "104104101", "client": "pc",
        "mobile_platform": "1", "province_id": "104104", "api_key": API_KEY,
        "user_id": "", "mars_cid": cookies.get("mars_cid", ""),
        "wap_consumer": "a", "standby_id": "nature", "keyword": keyword,
        "sort": "0", "pageOffset": str(page_offset), "channelId": "1",
        "gPlatform": "PC", "batchSize": str(batch),
        "_": str(int(time.time() * 1000)),
    }
    j = get_jsonp(s, SEARCH_URL, p, "getMerchandiseDroplets1", cookies)
    d = j.get("data", {})
    return [x["pid"] for x in d.get("products", []) if x.get("pid")], d.get("total", 0)


def get_comments(s, cookies, spu, page=1, page_size=20):
    p = {
        "callback": "getCommentDataCb", "app_name": "shop_pc", "app_version": "4.0",
        "warehouse": "VIP_NH", "fdc_area_id": "104104101", "client": "pc",
        "mobile_platform": "1", "province_id": "104104", "api_key": API_KEY,
        "user_id": "", "mars_cid": cookies.get("mars_cid", ""),
        "wap_consumer": "a", "spuId": spu, "page": str(page),
        "pageSize": str(page_size), "keyWordNlp": "全部",
        "_": str(int(time.time() * 1000)),
    }
    j = get_jsonp(s, COMMENT_URL, p, "getCommentDataCb", cookies)
    return j.get("data", []) if j.get("code") == 1 else []


def iso(ms):
    try:
        return datetime.datetime.fromtimestamp(
            ms / 1000, datetime.timezone(datetime.timedelta(hours=8))).isoformat()
    except Exception:
        return NA


def blank(crawl_time):
    return {k: NA for k in FIELDS} | {"platform": "vip", "crawl_time": crawl_time}


def to_row(item, crawl_time):
    rep = item.get("reputation", {})
    prod = item.get("reputationProduct", {})
    user = item.get("reputationUser", {})
    pid = str(prod.get("spuIdStr") or prod.get("goodsId") or NA)
    rid = str(rep.get("reputationId") or NA)
    imgs = [u for u in [prod.get("goodsImage"), prod.get("squareImage")] if u]
    uid = str(user.get("userIdentity") or user.get("authorUid") or NA)
    t = iso(rep.get("postTime"))
    r = blank(crawl_time)
    r["record_id"] = "vip_" + hashlib.md5(("vip|" + pid + "|" + rid).encode()).hexdigest()[:16]
    r["shop_id"] = str(prod.get("brandSn") or NA)          # 品牌编号，等价商户编号
    r["shop_name"] = prod.get("brandName") or NA
    r["ship_from"] = NA
    r["shop_star"] = NA
    r["sku_review_count"] = NA
    r["spu_review_count"] = NA
    r["price"] = norm_price(prod.get("vipShopPrice") or NA)
    r["category"] = "cat3_" + str(prod.get("cat3Id")) if prod.get("cat3Id") else NA
    r["sku_image_urls"] = NA
    r["spu_image_urls"] = json.dumps(imgs, ensure_ascii=False) if imgs else NA
    r["sku_desc"] = NA
    r["spu_desc"] = NA                                     # 实测 product_desc 填充 0/100
    r["review_id"] = rid
    r["user_id"] = hashlib.md5((uid + SALT).encode()).hexdigest()[:16]  # 本地派生
    r["review_date"] = t[:10] if t != NA else NA
    r["review_text"] = (rep.get("content") or "").replace("\n", " ").strip() or NA
    r["review_like_count"] = str(rep.get("usefulCount", 0))
    r["review_dislike_count"] = NA
    r["review_time"] = t
    r["truth_label"] = NA
    r["extra_json"] = json.dumps({
        "product_title": prod.get("goodsName") or prod.get("titleNoBrand"),
        "original_price": norm_price(prod.get("marketPrice")),
        "review_rating": RATING.get(rep.get("satisfiedStatus"), NA),
        "user_level": (str(user.get("memberLvl") or "") + "/" +
                       str(user.get("degreeNew") or "")).strip("/") or NA,
        "user_credit": str(user.get("vips") or NA),
        "review_lang": "zh",
        "spu_id": pid,
        "satisfied_status": rep.get("satisfiedStatus"),
        "ai_gen_disclosure": NA,
        "verified_purchase": NA,
        "merchant_reply": NA,
        "append_text": NA,
    }, ensure_ascii=False)
    return r


def main():
    ap = argparse.ArgumentParser(description="唯品会评论采集（安全速率、统一 24 列）")
    ap.add_argument("--state", default="", help="可选：Playwright storage_state JSON")
    ap.add_argument("--keyword", default="连衣裙")
    ap.add_argument("--pages-per-spu", type=int, default=5)
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--sleep", type=float, default=SLEEP, help="请求间隔，默认 1.2s，不得缩短")
    ap.add_argument("--out", default="vip_reviews.csv")
    args = ap.parse_args()
    if args.sleep < SLEEP:
        print("拒绝执行：--sleep 低于实测安全间隔 1.2s，不允许提速。", file=sys.stderr)
        sys.exit(2)

    crawl_time = datetime.datetime.now(
        datetime.timezone(datetime.timedelta(hours=8))).isoformat()
    cookies = load_cookies(args.state)
    s = requests.Session()
    rows, seen = [], set()
    stats = {"requests": 0, "per_pid": [], "empty_pages": 0}
    try:
        pids, total = search_pids(s, cookies, args.keyword)
        stats.update({"requests": 1, "search_pids": len(pids), "search_total": total})
        print(f"SEARCH ok: {len(pids)} pids, total={total}", flush=True)
        time.sleep(args.sleep)
        for spu in pids:
            if len(rows) >= args.limit:
                break
            got = 0
            for page in range(1, args.pages_per_spu + 1):
                if len(rows) >= args.limit:
                    break
                items = get_comments(s, cookies, spu, page=page, page_size=20)
                stats["requests"] += 1
                if not items:
                    stats["empty_pages"] += 1
                    break
                for it in items:
                    r = to_row(it, crawl_time)
                    if r["review_id"] in seen:
                        continue
                    seen.add(r["review_id"])
                    rows.append(r)
                    got += 1
                    if len(rows) >= args.limit:
                        break
                print(f"  {spu} p{page}: +{len(items)} (uniq={len(rows)})", flush=True)
                time.sleep(args.sleep)
            stats["per_pid"].append({"pid": spu, "comments": got})
            time.sleep(args.sleep)
    except TfsBlocked as e:
        print("STOP:", e, file=sys.stderr, flush=True)
    finally:
        with open(args.out, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            w.writeheader()
            w.writerows(rows)
        with open(os.path.splitext(args.out)[0] + ".jsonl", "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        fill = {k: sum(1 for r in rows if r[k] not in (NA, "[]", "{}", "", None)) for k in FIELDS}
        stats.update({"collected": len(rows), "field_fill": fill, "output": args.out})
        with open(os.path.splitext(args.out)[0] + "_stats.json", "w", encoding="utf-8") as f:
            json.dump(stats, f, ensure_ascii=False, indent=2)
        print(f"DONE collected={len(rows)} requests={stats['requests']} -> {args.out}", flush=True)
        print("FIELD FILL:", json.dumps(fill, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
