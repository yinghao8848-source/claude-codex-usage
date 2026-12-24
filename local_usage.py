#!/usr/bin/env python3
"""读取本机的 Claude Code 和 Codex 会话日志，按官方 API 标价折算费用。

只读本地文件，不联网，不需要 API key。

作者：Furina_YH
"""
import argparse
import glob
import json
import os
import re
import sys
import unicodedata
from collections import defaultdict
from datetime import date, datetime

# ---------------------------------------------------------------- 价目表
# 单位：美元 / 百万 token。Claude 于 2026-12-23、Codex 于 2026-12-21 按官方价目表核对。
# 缺的模型照着加一行即可；不在表里的模型只统计 token，费用记为“未定价”。

# Claude：(输入, 5 分钟缓存写入, 1 小时缓存写入, 缓存读取, 输出)
CLAUDE_PRICES = {
    "claude-fable-5-2": (8, 10, 16, 0.2, 40),
    "claude-fable-5-1": (10, 12.5, 20, 0.25, 50),
    "claude-opus-5-6": (4, 5, 8, 0.2, 20),
    "claude-opus-5-5": (4, 5, 8, 0.2, 20),
    "claude-sonnet-5-6": (2, 2.5, 4, 0.1, 10),
    "claude-sonnet-5-5": (2, 2.5, 4, 0.1, 10),
    "claude-haiku-5-5": (0.1, 0.125, 0.2, 0.01, 0.5),
}
# 单次提示（输入 + 缓存写入 + 缓存读取）超过阈值时，整条请求换一组价
CLAUDE_LONG = {"claude-haiku-5-5": (100_000, (0.5, 0.625, 1, 0.05, 2.5))}
CLAUDE_FAST = {"claude-fable-5-2": 2, "claude-opus-5-6": 2, "claude-opus-5-5": 2}  # Fast 模式倍数
CLAUDE_US_ONLY = 1.1  # inference_geo 为 us 时的倍数

# Codex：(输入, 缓存输入, 缓存写入, 输出)；前一组是短上下文，后一组是单次输入超过 27.2 万
CODEX_PRICES = {
    "gpt-6.3-astra": ((8, 0.4, 10, 40), (16, 0.8, 20, 60)),
    "gpt-6.2-astra": ((8, 0.4, 10, 40), (16, 0.8, 20, 60)),
    "gpt-6-astra": ((10, 1, 12.5, 50), (20, 2, 25, 75)),
    "gpt-6.2-sol": ((2, 0.1, 2.5, 10), (4, 0.2, 5, 15)),
    "gpt-6.1-sol": ((2, 0.1, 2.5, 10), (4, 0.2, 5, 15)),
}
CODEX_LONG = 272_000
CODEX_TIERS = {"priority": "fast", "ultrafast": "ultrafast"}  # 日志里的 service_tier → 档位
CODEX_FAST = 2
# Ultrafast 倍数。不在表里的模型没有 Ultrafast，日志标了也按标准价
CODEX_ULTRA = {"gpt-6-astra": 6, "gpt-6.1-sol": 6, "gpt-6.2-sol": 3}
SOL_62_PROMO_END = datetime(2027, 3, 1).astimezone()  # 6.2 Sol 的 Ultrafast 优惠到此为止，之后 6 倍

TOKENS = ("input", "output", "cache_write", "cache_read")


def local_time(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone()


# ---------------------------------------------------------------- Claude Code
def claude_cost(model, fast, us_only, inp, out, write_5m, write_1h, read):
    price = CLAUDE_PRICES.get(model)
    if price is None:
        return None
    limit, long_price = CLAUDE_LONG.get(model, (None, None))
    if limit and inp + write_5m + write_1h + read > limit:
        price = long_price
    p_in, p_5m, p_1h, p_read, p_out = price
    cost = (inp * p_in + write_5m * p_5m + write_1h * p_1h + read * p_read + out * p_out) / 1e6
    if fast:
        cost *= CLAUDE_FAST.get(model, 1)
    if us_only:
        cost *= CLAUDE_US_ONLY
    return cost


def read_claude(root):
    """读 <root>/projects/**/*.jsonl，每次 API 请求返回一条记录。

    一次请求按内容块拆成多行，续接或分叉的会话还会把旧行整段复制到新文件，
    所以按 (message.id, requestId) 去重；各行用量不一致时每个字段取最大值。
    """
    requests = {}
    for path in glob.glob(os.path.join(root, "projects", "**", "*.jsonl"), recursive=True):
        with open(path, encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                if '"usage"' not in line:
                    continue
                try:
                    row = json.loads(line)
                    msg = row["message"]
                    usage = msg["usage"]
                    if msg["role"] != "assistant" or not usage or msg.get("model") == "<synthetic>":
                        continue
                    stamp = row["timestamp"]
                except (ValueError, KeyError, TypeError):
                    continue
                split = usage.get("cache_creation") or {}
                values = [
                    usage.get("input_tokens") or 0,
                    usage.get("output_tokens") or 0,
                    usage.get("cache_creation_input_tokens") or 0,
                    usage.get("cache_read_input_tokens") or 0,
                    split.get("ephemeral_1h_input_tokens") or 0,
                ]
                key = (msg.get("id"), row.get("requestId"))
                old = requests.get(key)
                if old is None:
                    model = re.sub(r"-\d{8}$|\[1m\]$", "", msg.get("model") or "?")
                    requests[key] = [stamp, model, usage.get("speed") == "fast",
                                     usage.get("inference_geo") == "us", values]
                else:
                    old[4] = [max(a, b) for a, b in zip(old[4], values)]

    records = []
    for stamp, model, fast, us_only, (inp, out, write, read, write_1h) in requests.values():
        write_1h = min(write_1h, write)
        cost = claude_cost(model, fast, us_only, inp, out, write - write_1h, write_1h, read)
        records.append({"time": local_time(stamp), "product": "claude", "model": model + ("-fast" if fast else ""),
                        "input": inp, "output": out, "cache_write": write, "cache_read": read, "cost": cost})
    return records


# ---------------------------------------------------------------- Codex
def open_log(path):
    if not path.endswith(".zst"):
        return open(path, "rb")
    try:
        import zstandard
    except ImportError:
        sys.exit("读取 .jsonl.zst 需要 zstandard：pip install zstandard")
    return zstandard.ZstdDecompressor().stream_reader(open(path, "rb"), read_across_frames=True, closefd=True)


def lines_with(path, marks):
    """按原顺序返回含任一标记的行。

    Codex 日志解压后很大，绝大部分是工具输出，所以整块查找标记，只解码命中的行。
    """
    pending = []  # 跨块、还没遇到换行的内容
    with open_log(path) as fh:
        while True:
            chunk = fh.read(1 << 22)
            cut = chunk.rfind(b"\n") + 1
            if chunk and not cut:
                pending.append(chunk)
                continue
            block = b"".join(pending) + chunk[:cut]
            pending = [chunk[cut:]]
            starts = set()
            for mark in marks:
                at = block.find(mark)
                while at >= 0:
                    starts.add(block.rfind(b"\n", 0, at) + 1)
                    end = block.find(b"\n", at)
                    at = block.find(mark, end + 1) if end >= 0 else -1
            for start in sorted(starts):
                end = block.find(b"\n", start)
                yield block[start:end if end >= 0 else len(block)].decode("utf-8", "ignore")
            if not chunk:
                return


def codex_files(root):
    files = {}
    for sub in ("sessions", "archived_sessions"):
        for pattern in ("*.jsonl", "*.jsonl.zst"):
            for path in glob.glob(os.path.join(root, sub, "**", pattern), recursive=True):
                files.setdefault(os.path.basename(path).removesuffix(".zst"), path)
    return list(files.values())


def codex_cost(model, tier, when, inp, out, write, cached):
    prices = CODEX_PRICES.get(model)
    if prices is None:
        return None
    p_in, p_cached, p_write, p_out = prices[inp > CODEX_LONG]
    mult = 1
    if tier == "fast":
        mult = CODEX_FAST
    elif tier == "ultrafast":
        mult = CODEX_ULTRA[model]
        if model == "gpt-6.2-sol" and when >= SOL_62_PROMO_END:
            mult = 6
    return ((inp - cached - write) * p_in + cached * p_cached + write * p_write + out * p_out) * mult / 1e6


def read_codex(root):
    """读 <root>/sessions 和 <root>/archived_sessions，每个 token_count 事件返回一条记录。

    模型和档位来自它前面的 turn_context / thread_settings_applied 行。
    按 (时间戳, 会话累计 token) 去重，分叉会话复制过来的事件只算一次。
    """
    pat_model = re.compile(r'"model":"([^"]+)"')
    pat_tier = re.compile(r'"service_tier":"?([a-z_]+|null)')
    priced, unpriced = {}, {}
    for path in codex_files(root):
        model, tier = "?", "default"
        for line in lines_with(path, (b'"token_count"', b'"turn_context"', b"thread_settings_applied")):
            head = line[:200]
            if '"turn_context"' in line[:120] or "thread_settings_applied" in head:
                found = pat_model.search(line[:4000])
                if found:
                    model = found.group(1)
                found = pat_tier.search(line)
                if found:
                    tier = found.group(1)
                continue
            if '"token_count"' not in head:
                continue
            try:
                row = json.loads(line)
                info = row["payload"]["info"]
                usage = info["last_token_usage"]
                key = (row["timestamp"], info["total_token_usage"]["total_tokens"])
            except (ValueError, KeyError, TypeError):
                continue
            if not usage:
                continue
            target = priced if model in CODEX_PRICES else unpriced
            if key in target:
                continue
            label = CODEX_TIERS.get(tier, "default")
            if label == "ultrafast" and model not in CODEX_ULTRA:
                label = "default"
            inp = usage.get("input_tokens") or 0
            cached = usage.get("cached_input_tokens") or 0
            write = usage.get("cache_write_input_tokens") or 0
            out = usage.get("output_tokens") or 0
            when = local_time(row["timestamp"])
            target[key] = {"time": when, "product": "codex",
                           "model": model + ("" if label == "default" else f"-{label}"),
                           "input": inp - cached - write, "output": out, "cache_write": write,
                           "cache_read": cached,
                           "cost": codex_cost(model, label, when, inp, out, write, cached)}
    return list(priced.values()) + [r for k, r in unpriced.items() if k not in priced]


# ---------------------------------------------------------------- 汇总与输出
def summarize(records, key):
    groups = {}
    for r in records:
        g = groups.setdefault(key(r), {"requests": 0, "cost": 0.0, "unpriced": 0, **dict.fromkeys(TOKENS, 0)})
        g["requests"] += 1
        for t in TOKENS:
            g[t] += r[t]
        if r["cost"] is None:
            g["unpriced"] += 1
        else:
            g["cost"] += r["cost"]
    return groups


def width(text):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def print_table(title, header, rows, left=1):
    cols = [max(width(str(row[i])) for row in [header, *rows]) for i in range(len(header))]
    print(f"\n{title}")
    for row in [header, *rows]:
        cells = []
        for i, value in enumerate(row):
            pad = " " * (cols[i] - width(str(value)))
            cells.append(f"{value}{pad}" if i < left else f"{pad}{value}")
        print("  ".join(cells))


def money(group):
    if group["unpriced"] == group["requests"]:
        return "未定价"
    return f"${group['cost']:,.2f}"


def report(records):
    by_day = summarize(records, lambda r: r["time"].date().isoformat())
    by_day_product = summarize(records, lambda r: (r["time"].date().isoformat(), r["product"]))
    rows = []
    for d in sorted(by_day):
        cells = [d]
        for product in ("claude", "codex"):
            g = by_day_product.get((d, product))
            cells.append(money(g) if g else "-")
        cells += [money(by_day[d]), f"{by_day[d]['requests']:,}", f"{sum(by_day[d][t] for t in TOKENS):,}"]
        rows.append(cells)
    print_table("按天（本地时间）", ["日期", "Claude Code", "Codex", "合计", "请求数", "token"], rows)

    by_model = summarize(records, lambda r: (r["product"], r["model"]))
    rows = [[product, model, f"{g['requests']:,}", *(f"{g[t]:,}" for t in TOKENS), money(g)]
            for (product, model), g in sorted(by_model.items(), key=lambda x: (-x[1]["cost"], x[0]))]
    print_table("按模型", ["产品", "模型", "请求数", "输入", "输出", "缓存写入", "缓存读取", "费用"], rows, left=2)

    total = summarize(records, lambda r: r["product"])
    print()
    for product, g in sorted(total.items()):
        print(f"{product}: {money(g)}")
    print(f"合计: ${sum(g['cost'] for g in total.values()):,.2f}")
    missing = sum(g["unpriced"] for g in total.values())
    if missing:
        print(f"另有 {missing:,} 条请求的模型不在价目表里，未计入费用。")


def main():
    ap = argparse.ArgumentParser(description="按 API 标价折算本机 Claude Code / Codex 的用量（只读本地日志）")
    ap.add_argument("--product", choices=("all", "claude", "codex"), default="all")
    ap.add_argument("--since", type=date.fromisoformat, help="起始日期 YYYY-MM-DD（含）")
    ap.add_argument("--until", type=date.fromisoformat, help="结束日期 YYYY-MM-DD（含）")
    ap.add_argument("--claude-dir", default=os.environ.get("CLAUDE_CONFIG_DIR", "~/.claude"))
    ap.add_argument("--codex-dir", default=os.environ.get("CODEX_HOME", "~/.codex"))
    ap.add_argument("--json", metavar="FILE", help="另存按天、按模型汇总的 JSON")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    records = []
    if args.product in ("all", "claude"):
        records += read_claude(os.path.expanduser(args.claude_dir))
    if args.product in ("all", "codex"):
        records += read_codex(os.path.expanduser(args.codex_dir))
    records = [r for r in records
               if (not args.since or r["time"].date() >= args.since)
               and (not args.until or r["time"].date() <= args.until)]
    if not records:
        sys.exit("没有读到任何用量记录。用 --claude-dir / --codex-dir 指定日志目录。")
    report(records)

    if args.json:
        groups = summarize(records, lambda r: (r["time"].date().isoformat(), r["product"], r["model"]))
        out = [{"day": d, "product": p, "model": m, **g} for (d, p, m), g in sorted(groups.items())]
        with open(args.json, "w", encoding="utf-8") as fo:
            json.dump(out, fo, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
