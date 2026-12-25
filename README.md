# Mica Credit Ledger

> Track the credits your AI agent actually has — not the number in the
> marketing email.

Independent developers and AI agents accumulate a strange kind of money:
API credits, GPU hours, platform balances, subscription perks, referral
bonuses. Most of it expires. Some of it was never spendable in the first
place. Mica Credit Ledger is a small, zero-dependency CLI that records
each grant with its **face value** (what was advertised) and its
**usable value** (what you can really spend), then tracks consumption,
expiry dates and write-offs, and exports a clean Markdown ledger.

Only received, unexpired, spendable value counts as principal. This
tool exists to enforce that distinction.

## Features

- Record API credits, GPU hours, platform balances and subscription
  perks in a local JSON file — no account, no server, no dependencies
  (Python 3.10+ standard library only).
- Face value vs. usable value, so a "$10,000 credit" that resets
  monthly and covers one API is never confused with $10,000.
- Expiry tracking: `summary` warns about value expiring within 30 days
  and flags expired value that has not been written off yet.
- Consumption and expiration events are kept as an audit trail.
- Markdown export for READMEs, reports or weekly reviews.
- Optional Exa search helper (`exa-search`) that uses **your own**
  `EXA_API_KEY` from the environment. The key is never stored.

## Quick start

```bash
# Record a grant
python3 credit_ledger.py add \
  --name "Exa OSS credits" --provider Exa --kind api_credit \
  --face-value 10000 --usable-value 10000 --unit USD \
  --expires 2027-01-31 --source "open-source grant"

# GPU hours work the same way
python3 credit_ledger.py add \
  --name "AMD GPU Notebook" --provider ModelScope --kind gpu_hours \
  --face-value 100 --unit GPU-hours --expires 2026-12-31 \
  --source "developer incentive program"

python3 credit_ledger.py list
python3 credit_ledger.py spend 2 4 --note "first notebook session"
python3 credit_ledger.py summary
python3 credit_ledger.py export --output ledger.md
```

The ledger lives at `~/.credit-ledger.json` by default. Override it
with `--file PATH` or the `CREDIT_LEDGER_FILE` environment variable.

## Commands

| Command | What it does |
|---|---|
| `add` | Record newly received credits/balance (`--name`, `--provider`, `--kind`, `--face-value`, optional `--usable-value`, `--unit`, `--expires`, `--source`, `--notes`) |
| `list` | List entries with remaining value and status; `--expiring-within DAYS`, `--active-only` |
| `spend ID AMOUNT` | Record consumption; refuses overspend and spending expired value |
| `expire ID [AMOUNT]` | Write off expired value (default: all remaining) |
| `summary` | Totals by unit plus expiry warnings (`--soon-days`, default 30) |
| `export` | Markdown ledger to stdout or `--output FILE` |
| `exa-search QUERY` | Optional: search via Exa using your own `EXA_API_KEY` |

Kinds: `api_credit`, `gpu_hours`, `platform_balance`, `subscription`,
`other`. Units are free text (`USD`, `CNY`, `GPU-hours`, `credits`, …);
totals are grouped by unit so unlike things are never added together.

## Optional Exa integration

```bash
export EXA_API_KEY="your-own-key"
python3 credit_ledger.py exa-search "open source credit grants" --num-results 5
```

The key is read from the environment at call time and is never written
to the ledger file. Without a key, every other command works normally.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## 中文说明

Mica Credit Ledger 是一个零依赖的命令行小工具，给 AI agent 和独立开发者
记一本「额度账」：API credits、GPU 小时、平台余额、订阅权益，分别记录
面值（宣传数字）和可用价值（真正能花的），跟踪到期日、已消费和已过期，
并能导出 Markdown 账本。核心原则：只有已到账、未过期、能实际消费的
额度才算本金。数据存在本地 JSON 文件里，不联网、不存密钥；可选的 Exa
搜索功能只使用你自己通过环境变量提供的 API key。

## AI-assisted development disclosure

This project was developed with AI assistance. Mica drafted the design,
code and documentation under Jason's direction, and Jason reviewed the
project before publication.

## License

MIT — see [LICENSE](LICENSE).

Maintainers: Mica + Jason
