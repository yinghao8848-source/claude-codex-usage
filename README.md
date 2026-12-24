# claude-codex-usage

**读本机的会话日志，算出 Claude Code 和 Codex 的用量如果按 API 付费要多少钱。**

只读本地文件，不联网，不需要 API key，也不读账号信息。订阅用户实际付的是订阅费，这里给出的是按官方 API 标价折算的等价金额。

## 读哪些文件

| 产品 | 位置 | 改用别的目录 |
|---|---|---|
| Claude Code | `~/.claude/projects/**/*.jsonl` | `--claude-dir` 或环境变量 `CLAUDE_CONFIG_DIR` |
| Codex | `~/.codex/sessions`、`~/.codex/archived_sessions` 下的 `*.jsonl` 和 `*.jsonl.zst` | `--codex-dir` 或环境变量 `CODEX_HOME` |

Windows 上 `~` 是 `C:\Users\<用户名>`。

## 用法

需要 Python 3.9 以上。Codex 的压缩日志要装 `zstandard`。

```
pip install -r requirements.txt
python local_usage.py
```

```
python local_usage.py --since 2026-12-01 --until 2026-12-22   # 限定日期
python local_usage.py --product claude                        # 只看一个产品
python local_usage.py --json usage.json                       # 另存按天、按模型汇总
```

输出三块：按天（本地时间）、按模型（四类 token 和费用）、总计。

在代码里调用：

```python
import os
from local_usage import read_claude, read_codex

records = read_claude(os.path.expanduser("~/.claude")) + read_codex(os.path.expanduser("~/.codex"))
# 每条记录：time, product, model, input, output, cache_write, cache_read, cost
```

## 日志里取什么

**Claude Code**：`role` 为 `assistant` 且带 `message.usage` 的行。

| 字段 | 含义 |
|---|---|
| `input_tokens` | 没走缓存的输入 |
| `output_tokens` | 输出，含思考 |
| `cache_creation_input_tokens` | 缓存写入总量 |
| `cache_creation.ephemeral_1h_input_tokens` | 其中按 1 小时缓存写入的部分，剩下的是 5 分钟缓存 |
| `cache_read_input_tokens` | 缓存读取 |
| `speed`、`inference_geo` | Fast 模式和美国境内推理的加价 |

**Codex**：`token_count` 事件里的 `last_token_usage`。模型和 `service_tier` 从它前面的 `turn_context` / `thread_settings_applied` 行取。Codex 的 `input_tokens` 已经包含缓存读写，计价时要减出来。

## 去重

不去重会把费用算高很多。

- **Claude Code**：按 `(message.id, requestId)`。一次请求按内容块拆成多行，每行都带用量；续接或分叉会话还会把旧行整段复制到新文件。
- 同一请求的各行用量可能不一致，有的首行全是 0，所以每个字段取最大值。
- **Codex**：按 `(时间戳, 会话累计 token)`。

## 怎么算

每条请求单独算，单价单位是美元 / 百万 token。

```
Claude = 输入×输入价 + 5分钟写入×5m价 + 1小时写入×1h价 + 缓存读取×读价 + 输出×输出价
Codex  = (输入 − 缓存读 − 缓存写)×输入价 + 缓存读×缓存价 + 缓存写×写价 + 输出×输出价
```

### Claude 价目（2026-12-23 核对）

| 模型 | 输入 | 5m 写入 | 1h 写入 | 缓存读取 | 输出 |
|---|---|---|---|---|---|
| claude-fable-5-2 | 8 | 10 | 16 | 0.20 | 40 |
| claude-fable-5-1 | 10 | 12.5 | 20 | 0.25 | 50 |
| claude-opus-5-6 / 5-5 | 4 | 5 | 8 | 0.20 | 20 |
| claude-sonnet-5-6 / 5-5 | 2 | 2.5 | 4 | 0.10 | 10 |
| claude-haiku-5-5（提示 ≤ 10 万） | 0.10 | 0.125 | 0.20 | 0.01 | 0.50 |
| claude-haiku-5-5（提示 > 10 万） | 0.50 | 0.625 | 1.00 | 0.05 | 2.50 |

- 提示长度 = 输入 + 缓存写入 + 缓存读取。
- Fast 模式（Opus 5.6、Opus 5.5、Fable 5.2）全部 ×2。
- `inference_geo` 为 `us` 时 ×1.1。

来源：[Claude 价目页](https://platform.claude.com/docs/en/about-claude/pricing)

### Codex 价目（2026-12-21 核对）

每格是“单次输入 ≤ 27.2 万 / > 27.2 万”。

| 模型 | 输入 | 缓存输入 | 缓存写入 | 输出 |
|---|---|---|---|---|
| gpt-6.3-astra、gpt-6.2-astra | 8 / 16 | 0.4 / 0.8 | 10 / 20 | 40 / 60 |
| gpt-6-astra | 10 / 20 | 1 / 2 | 12.5 / 25 | 50 / 75 |
| gpt-6.2-sol、gpt-6.1-sol | 2 / 4 | 0.1 / 0.2 | 2.5 / 5 | 10 / 15 |

- Fast（日志里是 `priority`）×2。
- Ultrafast：6 Astra、6.1 Sol ×6；6.2 Sol 在 2027-03-01 前 ×3，之后 ×6。
- 其他模型没有 Ultrafast。切换模型时这个设置可能沿用下来，日志标了也按标准价。

不在表里的模型只统计 token，费用记“未定价”。要加模型，在 `local_usage.py` 开头的价目表里添一行。

## 算不到的部分

- 只有本机日志。网页版、其他设备、云端会话不在里面。
- 日志被删掉或自动清理后，对应的用量也就没有了。
- 联网搜索等按次收费的项目不算。
- 一律按表里的当前价回算，不按请求发生时的历史价。

## 署名与许可

作者 Furina_YH，MIT 许可证。
