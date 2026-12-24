#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""淘宝 mtop 签名接口真实评论采集器（登录态 + 开源签名方案，验证版）。

统一输出 24 列（与 dangdang_crawler.py / vip_crawler.py 完全一致），
取不到的一律 "NA"；平台独有字段放入 extra_json。

核心接口（2026-12-24 实测跑通，60 条真实评论 / 3 页）：
  https://h5api.m.taobao.com/h5/mtop.taobao.rate.detaillist.get/6.0/
  参数 jsv=2.7.2 & appKey=12574478 & t=13位毫秒 & sign & data
  sign = md5( token & t & 12574478 & data )
      token = _m_h5_tk cookie 值下划线前的 32 位
      data  = 紧凑 JSON（separators=(',', ':')），必须含 auctionNumId，不是 itemId
  data 例：{"auctionNumId":"891644124146","pageNo":1,"pageSize":20}
  可选商详：mtop.taobao.pcdetail.data.get/1.0（seller / skuBase / componentsVO）
            mtop.taobao.detail.getdetail/6.0（item.categoryId / images / descUrl）

签名依据：LeapYa/taobao-review-crawler（GitHub 7★，实测查证），
给出签名公式、32 字段契约、pageSize 上限 50、RGV587 退避 45~130s、
配额约 3 页/60s；并指出 userId 恒为 0、昵称掩码、like_count 稀疏。

登录态来源：
  --state 指向 Playwright storage_state JSON（含 _m_h5_tk / cookie2 / lgc 等）。
  也可 --tk 直接给 _m_h5_tk 值（此时需自行在 --cookie 里给完整 Cookie 头）。
  本脚本不保存任何凭证，不读取浏览器 Profile。

实测字段口径：ok 15 / derived 1(SKU评论数) / login 1(SPU描述文本) / absent 3
  absent = 用户编号、评论点踩数、商品真假标签（平台本身不暴露）

安全速率（严禁提速）：
  默认 --sleep 6.0s（验证轮实际使用 4.5/5/6s，取最保守者）；
  --conservative 用开源建议的 20s/页（3 页/60 秒）。
  单线程顺序、不并发、不压测、不循环刷接口、不绕过签名或风控。
  遇 RGV587 / FAIL_SYS_USER_VALIDATE / x5sec 等风控码立即停止，不重试。

用法：
  python taobao_crawler.py --state /path/login_live_state.json \
      --items 891644124146 --pages 3 --out taobao_reviews.csv
  python taobao_crawler.py --state ... --items 891644124146,666640816810 \
      --pages 5 --conservative
"""
import os
import re
import sys
import csv
import json
import time
import hashlib
import datetime
import argparse

import requests

API_HOST = "https://h5api.m.taobao.com/h5/"
APP_KEY = "12574478"
REVIEW_API = "mtop.taobao.rate.detaillist.get"
REVIEW_V = "6.0"
DETAIL_API = "mtop.taobao.pcdetail.data.get"
DETAIL_V = "1.0"
GETDETAIL_API = "mtop.taobao.detail.getdetail"
GETDETAIL_V = "6.0"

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
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 " \
     "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

RISK_CODES = ("RGV587", "FAIL_SYS_USER_VALIDATE", "FAIL_SYS_ILLEGAL_ACCESS",
              "_____tmd_____", "x5sec", "FAIL_BIZ_CAPTCHA")


class RiskBlocked(RuntimeError):
    """命中风控码，按约束立即停止。"""


def load_state(path):
    """从 Playwright storage_state 提取 .taobao.com 域 Cookie 头与 token。"""
    if not path or not os.path.exists(path):
        raise SystemExit("缺少登录态：请用 --state 指定 Playwright storage_state JSON "
                         "（含 _m_h5_tk），或用 --tk + --cookie 直接提供。")
    st = json.load(open(path, encoding="utf-8"))
    cs = [c for c in st.get("cookies", [])
          if "taobao.com" in c.get("domain", "") or "tmall.com" in c.get("domain", "")]
    cookie = "; ".join(f"{c['name']}={c['value']}" for c in cs)
    tk = next((c["value"] for c in cs if c["name"] == "_m_h5_tk"), "")
    return cookie, tk


def blank(crawl_time):
    return {k: NA for k in FIELDS} | {"platform": "taobao", "crawl_time": crawl_time}


def norm_price(v):
    """统一价格口径：仅保留数字，去掉 ￥/¥、逗号、空格，便于三平台合并。"""
    if v in (NA, None, "", [], {}):
        return NA
    s = re.sub(r"[^\d.]", "", str(v))
    return s if s else NA


class Mtop:
    def __init__(self, cookie, tk, sleep):
        self.s = requests.Session()
        self.cookie = cookie
        self.tk = tk
        self.sleep = sleep
        self.calls = 0
        self.s.headers.update({
            "User-Agent": UA,
            "Referer": "https://item.taobao.com/",
            "Accept": "application/json",
        })
        self.s.proxies = {"http": None, "https": None}  # 国内直连，token 与 host 域需匹配

    def token(self):
        return (self.tk or "").split("_")[0]

    def refresh_token(self, resp):
        m = re.search(r"_m_h5_tk=([^;]+)", resp.headers.get("Set-Cookie", "") or "")
        if m:
            self.tk = m.group(1)
            # 同步进 Cookie 头，避免下一次请求 token 与会话不一致
            parts = [p for p in self.cookie.split("; ") if not p.startswith("_m_h5_tk=")]
            parts.append("_m_h5_tk=" + self.tk)
            self.cookie = "; ".join(parts)

    def call(self, api, ver, data, _retried=False):
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        t = str(int(time.time() * 1000))
        sign = hashlib.md5(f"{self.token()}&{t}&{APP_KEY}&{body}".encode()).hexdigest()
        params = {"jsv": "2.7.2", "appKey": APP_KEY, "t": t, "sign": sign, "data": body}
        r = self.s.get(API_HOST + api + "/" + ver + "/", params=params,
                       headers={"Cookie": self.cookie}, timeout=25)
        self.calls += 1
        try:
            j = r.json()
        except Exception:
            raise RiskBlocked(f"{api} 返回非 JSON（HTTP {r.status_code}），已停止。")
        ret = "::".join(str(x) for x in j.get("ret", []))
        if any(c in ret for c in RISK_CODES):
            raise RiskBlocked(f"{api} 风控码 {ret}，立即停止，不重试、不绕过。")
        if "FAIL_SYS_TOKEN_EMPTY" in ret and not _retried:
            self.refresh_token(r)
            time.sleep(self.sleep)
            return self.call(api, ver, data, _retried=True)
        return j, ret


def dig(obj, *path, default=NA):
    cur = obj
    for k in path:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(k)
        if cur is None:
            return default
    return cur if cur not in ("", [], {}) else default


def get_detail(m, item, detail_data):
    """可选商详增强；data 结构由页面生成，可用 --detail-data 覆盖。"""
    if not detail_data:
        return {}
    try:
        j, ret = m.call(DETAIL_API, DETAIL_V, detail_data)
        if "SUCCESS" not in ret:
            print(f"  detail 跳过: {ret}", flush=True)
            return {}
        return (j.get("data") or {})
    except RiskBlocked:
        raise


def parse_detail(d):
    comp = d.get("componentsVO") or {}
    seller = d.get("seller") or {}
    store = comp.get("storeCardVO") or {}
    price = comp.get("priceVO") or {}
    head = comp.get("headImageVO") or {}
    skubase = d.get("skuBase") or {}
    sku_core = d.get("skuCore") or {}
    sku_imgs, sku_names, sku_prices = [], [], []
    for prop in skubase.get("props") or []:
        for v in prop.get("values") or []:
            if v.get("image"):
                sku_imgs.append(v["image"])
            if v.get("name"):
                sku_names.append(v["name"])
    for sid, info in (sku_core.get("sku2info") or {}).items():
        p = dig(info, "price", "priceText", default=NA)
        if p != NA:
            sku_prices.append({"skuId": sid, "price": p})
    return {
        "shop_id": str(dig(seller, "shopId", default=dig(seller, "sellerId", default=NA))),
        "shop_name": dig(seller, "shopName", default=dig(store, "shopName", default=NA)),
        "ship_from": dig(comp, "deliveryVO", "deliveryFromAddr", default=NA),
        "shop_star": dig(store, "overallScore", default=dig(store, "starNum", default=NA)),
        "price": norm_price(dig(price, "price", "priceText", default=NA)),
        "category": str(dig(d, "item", "categoryId", default=NA)),
        "sku_image_urls": sku_imgs,
        "spu_image_urls": list(dig(head, "images", default=[]) or []),
        "sku_desc": " / ".join(sku_names[:20]) if sku_names else NA,
        "spu_desc": dig(d, "item", "subtitle", default=NA),  # 仅 subtitle，长描述需另取
        "sku_prices": sku_prices,
        "shop_url": dig(seller, "pcShopUrl", default=NA),
        "seller_id": dig(seller, "sellerId", default=NA),
        "guarantee": dig(comp, "extensionInfoVO", default={}),
    }


def to_row(rate, item, det, summary, crawl_time, sku_counts):
    r = blank(crawl_time)
    rid = str(rate.get("id") or NA)
    r["record_id"] = "tb_" + hashlib.md5(("tb|" + str(item) + "|" + rid).encode()).hexdigest()[:16]
    for k in ("shop_id", "shop_name", "ship_from", "shop_star", "price", "category", "sku_desc", "spu_desc"):
        r[k] = det.get(k, NA)
    if det.get("sku_image_urls"):
        r["sku_image_urls"] = json.dumps(det["sku_image_urls"], ensure_ascii=False)
    if det.get("spu_image_urls"):
        r["spu_image_urls"] = json.dumps(det["spu_image_urls"], ensure_ascii=False)
    r["sku_review_count"] = str(sku_counts.get(str(rate.get("skuId")), NA)) \
        if sku_counts else NA  # 本批次内按 skuId 聚合计数（非平台原生 SKU 评论总数）
    r["spu_review_count"] = str(summary.get("total") or summary.get("feedAllCount") or NA)
    r["review_id"] = rid
    r["user_id"] = NA  # 平台 userId 恒为 '0'、昵称掩码，不视为真实用户编号
    fd = str(rate.get("feedbackDate") or "")
    ymd = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", fd)
    r["review_date"] = "%s-%02d-%02d" % (ymd.group(1), int(ymd.group(2)), int(ymd.group(3))) if ymd else NA
    r["review_text"] = (rate.get("feedback") or "").replace("\n", " ").strip() or NA
    inter = rate.get("interactInfo") or {}
    r["review_like_count"] = str(inter.get("likeCount", NA))
    r["review_dislike_count"] = NA  # 只有 alreadyDislike/dislikeReasons，无踩数
    r["review_time"] = str(rate.get("createTime") or rate.get("createTimeInterval") or NA)
    r["truth_label"] = NA  # 无原生真假标签
    r["extra_json"] = json.dumps({
        "item_id": item, "sku_id": rate.get("skuId"),
        "sku_map": rate.get("skuMap"), "sku_value_str": rate.get("skuValueStr"),
        "user_nick_masked": rate.get("userNick") or rate.get("reduceUserNick"),
        "credit_level": rate.get("creditLevel"), "rate_type": rate.get("rateType"),
        "merchant_reply": rate.get("reply"),
        "review_image_urls": rate.get("feedPicPathList") or [],
        "appended_feed": rate.get("appendedFeed"),
        "read_count": inter.get("readCount"), "comment_count": inter.get("commentCount"),
        "ai_photo_tag_text_global": summary.get("aiPhotoTagText"),
        "shop_url": det.get("shop_url"), "seller_id": det.get("seller_id"),
        "total_page": summary.get("totalPage"),
    }, ensure_ascii=False)
    return r


def main():
    ap = argparse.ArgumentParser(description="淘宝 mtop 评论采集（安全速率、统一 24 列）")
    ap.add_argument("--state", default="", help="Playwright storage_state JSON 路径")
    ap.add_argument("--tk", default="", help="直接给 _m_h5_tk 值")
    ap.add_argument("--cookie", default="", help="配合 --tk 的完整 Cookie 头")
    ap.add_argument("--items", default="891644124146", help="逗号分隔的 itemId")
    ap.add_argument("--pages", type=int, default=3)
    ap.add_argument("--page-size", type=int, default=20)
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--sleep", type=float, default=6.0, help="页间隔秒数，默认 6.0（不得缩短）")
    ap.add_argument("--conservative", action="store_true", help="用开源建议 20s/页（3页/60s）")
    ap.add_argument("--detail-data", default="", help="可选：pcdetail.data.get 的 data JSON 字符串")
    ap.add_argument("--out", default="taobao_reviews.csv")
    args = ap.parse_args()
    sleep = 20.0 if args.conservative else args.sleep
    if sleep < 4.5:
        print("拒绝执行：间隔低于实测最保守值 4.5s，不允许提速。", file=sys.stderr)
        sys.exit(2)

    cookie, tk = (args.cookie, args.tk) if args.tk else load_state(args.state)
    if not tk:
        print("缺少 _m_h5_tk：请先以正常浏览器登录淘宝并导出 storage_state。", file=sys.stderr)
        sys.exit(2)
    crawl_time = datetime.datetime.now(
        datetime.timezone(datetime.timedelta(hours=8))).isoformat()
    m = Mtop(cookie, tk, sleep)
    rows, seen, stats = [], set(), {"calls": 0, "per_item": [], "empty_pages": 0}
    try:
        for item in [x.strip() for x in args.items.split(",") if x.strip()]:
            if len(rows) >= args.limit:
                break
            det = {}
            if args.detail_data:
                try:
                    ddata = json.loads(args.detail_data)
                except Exception:
                    print("--detail-data 不是合法 JSON", file=sys.stderr)
                    sys.exit(2)
                d = get_detail(m, item, ddata)
                det = parse_detail(d) if d else {}
                time.sleep(sleep)
            summary, rates = {}, []
            for page in range(1, args.pages + 1):
                if len(rates) >= args.limit:
                    break
                j, ret = m.call(REVIEW_API, REVIEW_V,
                                {"auctionNumId": item, "pageNo": page,
                                 "pageSize": args.page_size})
                if "SUCCESS" not in ret:
                    print(f"  {item} p{page} 非成功: {ret}，停止该商品。", flush=True)
                    break
                data = j.get("data") or {}
                summary.update({k: v for k, v in data.items() if k != "rateList"})
                ex = data.get("extraInfo") or {}
                summary["aiPhotoTagText"] = ex.get("aiPhotoTagText")
                page_rates = data.get("rateList") or []
                if not page_rates:
                    stats["empty_pages"] += 1
                    break
                rates.extend(page_rates)
                print(f"  {item} p{page}: +{len(page_rates)} (batch={len(rates)})", flush=True)
                time.sleep(sleep)
            # 两阶段落行：先汇总本批次全部 rate，再统一算 sku_counts，
            # 避免同一 skuId 的 sku_review_count 因分页而出现列内口径不一致。
            sku_counts = {}
            for rt in rates:
                sid = str(rt.get("skuId") or "")
                if sid:
                    sku_counts[sid] = sku_counts.get(sid, 0) + 1
            got = 0
            for rt in rates:
                if len(rows) >= args.limit:
                    break
                rid = str(rt.get("id") or "")
                if rid in seen:
                    continue
                seen.add(rid)
                rows.append(to_row(rt, item, det, summary, crawl_time, sku_counts))
                got += 1
            stats["per_item"].append({"item": item, "comments": got})
    except RiskBlocked as e:
        print("STOP:", e, file=sys.stderr, flush=True)
    finally:
        stats["calls"] = m.calls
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
        print(f"DONE collected={len(rows)} calls={m.calls} -> {args.out}", flush=True)
        print("FIELD FILL:", json.dumps(fill, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
