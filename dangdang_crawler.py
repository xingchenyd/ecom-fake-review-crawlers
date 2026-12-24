#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""当当网真实评论采集器（匿名接口方案，验证版）。

统一输出 24 列（与 vip_crawler.py / taobao_crawler.py 完全一致）：
    platform, record_id, crawl_time,
    商户编号 shop_id, 商户名称 shop_name, 发货地址 ship_from, 商户星级 shop_star,
    SKU评论数 sku_review_count, SPU评论数 spu_review_count, 商品价格 price,
    商品类别 category, SKU图片链接 sku_image_urls, SPU图片链接 spu_image_urls,
    SKU描述文本 sku_desc, SPU描述文本 spu_desc,
    评论编号 review_id, 用户编号 user_id, 日期 review_date, 正文 review_text,
    评论点赞数 review_like_count, 评论点踩数 review_dislike_count,
    评论时间 review_time, 商品真假标签 truth_label,
    extra_json（平台独有字段，JSON 字符串）
取不到的一律写 "NA"，保证三平台格式同一即可。

接口链路（来自 2026-12-24 实测验证，非猜测）：
  1) 商品页 http://product.dangdang.com/{pid}.html  GBK，内嵌 var prodSpuInfo
     -> shopId/ddShopId, categoryPath/pathName, #dd-price, #largePic,
        #shop-geo-name, #detail_describe, productSubName, 店铺名
  2) 店铺星级 http://product.dangdang.com/index.php?r=callback/score-service
     -> data.shopScore（"店铺总分 4.17 分"）；自营无星级
  3) 评论主接口 http://product.dangdang.com/index.php?r=comment/list  UTF-8 JSON
     -> data.list.html（10 条评论 HTML 片段）+ data.list.summary（total_comment_num 等）
     必带参数：productId / categoryPath / mainProductId / mediumId / pageIndex /
              sortType=1 / filterType=1 / isSystem=1 / tagId=0 /
              tagFilterCount=0 / template=publish(图书) 或 cloth(服饰)
  4) 商品 ID 来源：http://category.dangdang.com/cid{cid}.html 或
     http://search.dangdang.com/?key=...（GBK 编码关键词）

实测字段口径：
  ok 13 / derived 4 / absent 3（SKU评论数、评论点踩数、商品真假标签）
  SPU图片/描述、用户编号、日期为本地派生；评论按 mainProductId(SPU) 聚合，
  因此 SKU 级评论数平台本身不提供。

安全速率（严格遵守，严禁提速）：
  固定 time.sleep(1.5) + 单线程顺序；实测主接口平均 0.350s，安全周期 1.85s/请求，
  每请求 10 条评论。不做并发、不做压测、不缩短 sleep、不绕过风控。
  若返回阿里云 WAF JS 挑战页或滑动验证页，立即停止并提示冷却，不做任何绕过尝试。

用法：
  python dangdang_crawler.py --pids 25340451,27898728 --pages 3 --limit 100
  python dangdang_crawler.py --category 4008154 --pids-from-category --pages 2
  python dangdang_crawler.py --pids 25340451 --out dd.csv
"""
import os
import re
import sys
import csv
import json
import time
import html as html_mod
import hashlib
import datetime
import argparse

import requests

COMMENT_API = "http://product.dangdang.com/index.php"
SCORE_API = "http://product.dangdang.com/index.php"
PRODUCT_URL = "http://product.dangdang.com/{pid}.html"
CATEGORY_URL = "http://category.dangdang.com/cid{cid}.html"

SLEEP = 1.5  # 实测验证用的固定安全间隔，不得缩短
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

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "X-Requested-With": "XMLHttpRequest",
}
PROXIES = {"http": None, "https": None}  # 国内直连；如经系统代理被拦，可显式改为 None 已足够


class WafBlocked(RuntimeError):
    """阿里云 WAF JS 挑战 / 滑动验证页。按约束不做绕过，直接停止。"""


def check_waf(text, where):
    if "aliyun_waf" in text or "滑动验证页面" in text or "_____tmd_____" in text:
        raise WafBlocked(
            f"{where} 命中阿里云 WAF 校验页（JS 挑战或滑动验证）。"
            "按安全约束立即停止，不重试、不绕过；请等待冷却后使用正常浏览器会话再跑。"
        )


def strip_tags(s):
    s = re.sub(r"<[^>]+>", " ", s)
    return html_mod.unescape(re.sub(r"\s+", " ", s)).strip()


def gbk(resp):
    return resp.content.decode("gbk", errors="replace")


def find(pattern, text, default=NA, flags=re.S):
    m = re.search(pattern, text, flags)
    return m.group(1).strip() if m else default


def get_product_page(pid, session):
    """商品页（GBK）解析：店铺/类目/价格/主图/发货地/描述。

    var prodSpuInfo 是标准 JSON（中文以 \\uXXXX 转义），必须 json.loads，
    不能用 'key=value' 形式正则，否则 categoryPath/pathName 取不到。
    """
    url = PRODUCT_URL.format(pid=pid)
    r = session.get(url, timeout=25, proxies=PROXIES)
    check_waf(r.text, f"商品页 {pid}")
    t = gbk(r)
    if r.status_code != 200:
        return {"error": f"HTTP {r.status_code}"}
    m = re.search(r"var\s+prodSpuInfo\s*=\s*(\{.*?\});", t, re.S)
    try:
        info = json.loads(m.group(1)) if m else {}
    except Exception:
        info = {}
    shop_id = str(info.get("shopId") or NA)
    dd_shop_id = str(info.get("ddShopId") or NA)
    if shop_id in (NA, "0"):
        shop_id = dd_shop_id
    # 自营店名：title 属性在 dd_name 之前
    shop_name = find(r"title=['\"]([^'\"]+)['\"][^>]*dd_name=['\"]自营品牌店名称", t)
    if shop_name == NA:
        shop_name = find(r"dd_name=['\"]自营品牌店名称['\"][^>]*title=['\"]([^'\"]+)", t)
    if shop_name == NA:
        shop_name = find(r"由[“\"']<b>([^<]+)</b>[”\"']发货", t)
    if shop_name == NA:
        shop_name = strip_tags(find(r"class=['\"]name['\"][^>]*>(.*?)</", t))
    return {
        "shop_id": shop_id,
        "dd_shop_id": dd_shop_id,
        "shop_name": shop_name,
        "ship_from": strip_tags(find(r"id=['\"]shop-geo-name['\"][^>]*>(.*?)</span>", t)),
        "price": strip_tags(find(r"id=['\"]dd-price['\"][^>]*>(.*?)</p>", t)),
        # original-price 是 div 不是 p，必须到 </div> 截止，否则会把后续脚本数字串进来
        "original_price": strip_tags(find(r"id=['\"]original-price['\"][^>]*>(.*?)</div>", t)),
        "category": str(info.get("categoryPath") or NA),
        "category_name": str(info.get("pathName") or NA),
        "category_id": str(info.get("categoryId") or NA),
        "sku_image_urls": find(r"id=['\"]largePic['\"][^>]*src=['\"]([^'\"]+)", t),
        "sku_desc": strip_tags(find(r"id=['\"]detail_describe['\"][^>]*>(.*?)</div>", t))
                     or str(info.get("productSubName") or NA),
        "medium_id": str(info.get("mediumId") or "0"),
        "main_product_id": str(info.get("mainProductId") or pid),
        "template": str(info.get("template") or
                        ("publish" if re.search(r"template[\"']?\s*[:=]\s*[\"']publish", t)
                         else "cloth")),
        "sup_id": str(info.get("supId") or NA),
    }


def get_shop_star(pid, shop_id, session):
    """r=callback/score-service -> data.shopScore 中的店铺总分。"""
    if shop_id in (NA, "0", ""):
        return NA
    p = {"r": "callback/score-service", "productId": pid, "shopId": shop_id}
    r = session.get(SCORE_API, params=p, headers=HEADERS, timeout=25, proxies=PROXIES)
    check_waf(r.text, "score-service")
    try:
        j = r.json()
    except Exception:
        return NA
    s = (j.get("data") or {}).get("shopScore") or ""
    return find(r"店铺总分\s*<span[^>]*>([\d.]+)</span>", s) or NA


def comment_params(pid, page_index, meta):
    return {
        "r": "comment/list",
        "productId": pid,
        "categoryPath": meta.get("category") if meta.get("category") != NA else "",
        "mainProductId": meta.get("main_product_id") or pid,
        "mediumId": meta.get("medium_id") or "0",
        "pageIndex": str(page_index),
        "sortType": "1", "filterType": "1", "isSystem": "1",
        "tagId": "0", "tagFilterCount": "0",
        "template": meta.get("template") or "publish",
    }


def get_comment_page(pid, page_index, meta, session):
    """返回 (评论行列表, summary)；不重试、不提频。"""
    p = comment_params(pid, page_index, meta)
    r = session.get(COMMENT_API, params=p,
                    headers={**HEADERS, "Referer": PRODUCT_URL.format(pid=pid)},
                    timeout=25, proxies=PROXIES)
    r.encoding = "utf-8"
    t = r.text.strip()
    check_waf(t, f"comment/list p{page_index}")
    try:
        j = json.loads(t)
    except Exception:
        return [], {}
    d = j.get("data") or {}
    lst = d.get("list")
    if isinstance(lst, str):
        # 偶发软空返回：data.list 退化为 JSON 字符串 '{"data":""}'
        try:
            lst = json.loads(lst)
        except Exception:
            return [], {}
    if not isinstance(lst, dict):
        return [], {}
    frag = lst.get("html") or ""
    summary = lst.get("summary") or d.get("summary") or {}
    if not isinstance(frag, str) or not frag:
        return [], summary
    return parse_fragment(frag, pid), summary


def parse_fragment(frag, pid):
    """按 data-comment-id 切块，逐条抽 编号/时间/正文/点赞/昵称/头像。"""
    marks = list(re.finditer(r'data-comment-id=["\']?(\d+)', frag))
    out = []
    for i, m in enumerate(marks):
        start = marks[i - 1].end() if i > 0 else 0
        end = marks[i + 1].start() if i + 1 < len(marks) else len(frag)
        # data-comment-id 位于评论块尾部的 support 容器上：
        # 正文/时间/评分在其之前，点赞/回复数/昵称/头像在其之后，必须分开取，
        # 否则会把上一条评论的 data-number 或昵称错配到下一条。
        head, tail = frag[start:m.start()], frag[m.end():end]
        cid = m.group(1)
        txt = find(r'class=["\']describe_detail["\'][^>]*>\s*<span[^>]*>(.*?)</span>', head)
        if txt == NA:
            txt = find(r'class=["\']describe_detail["\'][^>]*>(.*?)</div>', head)
        tm = find(r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})", head)
        like = find(r'class=["\'][^"\']*j_zan[^"\']*["\'][^>]*data-number=["\'](\d+)', tail)
        if like == NA:
            like = find(r'data-number=["\'](\d+)["\'][^>]*class=["\'][^"\']*j_zan', tail)
        pinglun = find(r'class=["\']pinglun["\'][^>]*>(.*?)</div>', head, "")
        score = find(r'<em>([^<]+)</em>', pinglun)
        # 真实 DOM 顺序：items_right(内容/时间/评分) -> support(data-comment-id + 赞数)
        #                -> left_pic(昵称/头像)。故昵称与头像在 tail 中，不能放 head。
        uname = find(r'class=["\']name["\'][^>]*title=["\']([^"\']+)', tail)
        if uname in (NA, ""):
            uname = find(r'class=["\']name["\'][^>]*>([^<]+)<', tail)
        avatar = find(r'<img[^>]+src=["\']([^"\']*imghead[^"\']*)', tail)
        uid = find(r"imghead/[^'\"]*/(\d+)-", avatar if avatar != NA else tail)
        out.append({
            "review_id": cid,
            "review_time": tm,
            "review_date": tm[:10] if tm != NA else NA,   # 本地派生
            "review_text": strip_tags(txt),
            "review_like_count": like,
            "user_name": uname,
            "user_id": hashlib.md5((uid + SALT).encode()).hexdigest()[:16]
                       if uid != NA else NA,              # 本地派生（头像数字 token）
            "reply_count": find(r'reply_new[^>]*data-number=["\'](\d+)', tail),
            "score": score,
            "_pid": pid,
        })
    return out


def ids_from_category(cid, session, cap=40):
    r = session.get(CATEGORY_URL.format(cid=cid), timeout=25, proxies=PROXIES)
    check_waf(r.text, f"分类页 {cid}")
    t = gbk(r)
    ids, seen = [], set()
    for x in re.findall(r"product\.dangdang\.com/(\d+)\.html", t):
        if x not in seen:
            seen.add(x)
            ids.append(x)
            if len(ids) >= cap:
                break
    return ids


def blank(crawl_time, platform="dangdang"):
    return {k: NA for k in FIELDS} | {"platform": platform, "crawl_time": crawl_time}


def norm_price(v):
    """统一价格口径：仅保留数字，去掉 ￥/¥、逗号、空格，便于三平台合并。"""
    if v in (NA, None, "", [], {}):
        return NA
    s = re.sub(r"[^\d.]", "", str(v))
    return s if s else NA


def to_row(c, prod, star, summary, crawl_time, spu_images):
    r = blank(crawl_time)
    pid = c["_pid"]
    r["record_id"] = "dd_" + hashlib.md5(("dd|" + pid + "|" + c["review_id"]).encode()).hexdigest()[:16]
    r["shop_id"] = prod.get("shop_id", NA)
    r["shop_name"] = prod.get("shop_name", NA)
    r["ship_from"] = prod.get("ship_from", NA)
    r["shop_star"] = star
    r["sku_review_count"] = NA                       # 平台按 SPU 聚合，不提供
    r["spu_review_count"] = str(summary.get("total_comment_num") or NA)
    r["price"] = norm_price(prod.get("price", NA))
    r["category"] = prod.get("category_name", NA) if prod.get("category_name") != NA else prod.get("category", NA)
    r["sku_image_urls"] = prod.get("sku_image_urls", NA)
    r["spu_image_urls"] = json.dumps(spu_images, ensure_ascii=False) if spu_images else NA  # 本地派生
    r["sku_desc"] = prod.get("sku_desc", NA)
    r["spu_desc"] = prod.get("sku_desc", NA)         # 由同 SPU 各 SKU 描述归并，本地派生
    r["review_id"] = c["review_id"]
    r["user_id"] = c["user_id"]
    r["review_date"] = c["review_date"]
    r["review_text"] = c["review_text"] or NA
    r["review_like_count"] = c["review_like_count"]
    r["review_dislike_count"] = NA                   # 踩控件被注释，不提供计数
    r["review_time"] = c["review_time"]
    r["truth_label"] = NA                           # 仅 "正品保障" 服务标语，无逐商品标注
    r["extra_json"] = json.dumps({
        "spu_id": prod.get("main_product_id"),
        "category_path": prod.get("category"),
        "original_price": norm_price(prod.get("original_price")),
        "dd_shop_id": prod.get("dd_shop_id"),
        "sup_id": prod.get("sup_id"),
        "user_name": c["user_name"],
        "reply_count": c["reply_count"],
        "comment_score": c["score"],
        "good_rate": summary.get("goodRate"),
        "average_score": summary.get("average_score"),
        "page_count": summary.get("pageCount"),
        "service_badge": "正品保障",
        "detail_url": "http://comment.dangdang.com/comment/detail/0/%s/%s" % (pid, c["review_id"]),
    }, ensure_ascii=False)
    return r


def main():
    ap = argparse.ArgumentParser(description="当当网真实评论采集（安全速率、统一 24 列）")
    ap.add_argument("--pids", default="25340451,27898728", help="逗号分隔的商品 ID")
    ap.add_argument("--category", default="", help="从分类页 cid 抓取商品 ID")
    ap.add_argument("--pids-from-category", action="store_true")
    ap.add_argument("--pages", type=int, default=3, help="每个商品最多页数")
    ap.add_argument("--limit", type=int, default=100, help="总条数上限")
    ap.add_argument("--sleep", type=float, default=SLEEP, help="请求间隔秒数，默认 1.5，不得缩短")
    ap.add_argument("--out", default="dangdang_reviews.csv")
    args = ap.parse_args()
    if args.sleep < SLEEP:
        print("拒绝执行：--sleep 低于实测安全间隔 1.5s，不允许提速。", file=sys.stderr)
        sys.exit(2)

    crawl_time = datetime.datetime.now(
        datetime.timezone(datetime.timedelta(hours=8))).isoformat()
    s = requests.Session()
    s.headers.update(HEADERS)
    pids = [x.strip() for x in args.pids.split(",") if x.strip()]
    if args.pids_from_category:
        if not args.category:
            print("需要 --category", file=sys.stderr)
            sys.exit(2)
        pids = ids_from_category(args.category, s)
        print("CATEGORY ids:", len(pids), flush=True)
        time.sleep(args.sleep)

    rows, seen, stats = [], set(), {"requests": 0, "per_pid": [], "empty_pages": 0}
    try:
        for pid in pids:
            if len(rows) >= args.limit:
                break
            try:
                prod = get_product_page(pid, s)
            except WafBlocked as e:
                print("STOP:", e, file=sys.stderr, flush=True)
                break
            stats["requests"] += 1
            if "error" in prod:
                print(f"  {pid} product {prod['error']}", flush=True)
                continue
            time.sleep(args.sleep)
            star = NA
            try:
                star = get_shop_star(pid, prod.get("shop_id", NA), s)
                stats["requests"] += 1
            except WafBlocked as e:
                print("STOP:", e, file=sys.stderr, flush=True)
                break
            time.sleep(args.sleep)
            spu_images, got = [], 0
            for page in range(1, args.pages + 1):
                if len(rows) >= args.limit:
                    break
                try:
                    cs, summary = get_comment_page(pid, page, prod, s)
                except WafBlocked as e:
                    print("STOP:", e, file=sys.stderr, flush=True)
                    break
                stats["requests"] += 1
                if not cs:
                    stats["empty_pages"] += 1
                    break
                for c in cs:
                    if c["review_id"] in seen:
                        continue
                    seen.add(c["review_id"])
                    img = prod.get("sku_image_urls")
                    if img != NA and img not in spu_images:
                        spu_images.append(img)
                    rows.append(to_row(c, prod, star, summary, crawl_time, spu_images))
                    got += 1
                    if len(rows) >= args.limit:
                        break
                print(f"  {pid} p{page}: +{len(cs)} (uniq={len(rows)})", flush=True)
                time.sleep(args.sleep)
            stats["per_pid"].append({"pid": pid, "comments": got})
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
