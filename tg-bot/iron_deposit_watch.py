#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""IRON exchange deposit/withdrawal status watcher (Python 3.6 stdlib).

Checks Gate.io public API for IRON deposit_disabled / withdraw_disabled.
When the status CHANGES vs last run, sends a TG alert via tg_send.py.
First run: records baseline and announces current status.

Crontab (every 6 hours):
0 */6 * * * root cd /www/wwwroot/stonevast/tg-bot && python3 iron_deposit_watch.py >> iron_watch.log 2>&1
"""
import json
import os
import subprocess
import sys
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE, 'iron_watch_state.json')

GATE_URL = 'https://api.gateio.ws/api/v4/spot/currencies/IRON'
MEXC_PAIR_URL = 'https://api.mexc.com/api/v3/exchangeInfo?symbol=IRONUSDT'


def http_json(url, timeout=30):
    req = urllib.request.Request(url, headers={'User-Agent': 'stonevast-watch/1.0'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))


def gate_status():
    d = http_json(GATE_URL)
    chains = d.get('chains') or []
    chain = chains[0] if chains else {}
    return {
        'exchange': 'Gate',
        'deposit_disabled': bool(d.get('deposit_disabled', True)),
        'withdraw_disabled': bool(d.get('withdraw_disabled', True)),
        'trade_disabled': bool(d.get('trade_disabled', True)),
        'chain_status_raw': chain.get('name', 'IRON'),
    }


def load_state():
    if not os.path.exists(STATE_FILE):
        return None
    try:
        with open(STATE_FILE, 'r') as f:
            return json.load(f)
    except Exception:
        return None


def save_state(state):
    tmp = STATE_FILE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_FILE)


def send_tg(text):
    sender = os.path.join(BASE, 'tg_send.py')
    p = subprocess.Popen([sys.executable, sender], stdin=subprocess.PIPE)
    p.communicate(text.encode('utf-8'), timeout=60)
    return p.returncode == 0


def main():
    last = load_state()
    try:
        cur = gate_status()
    except Exception as e:
        print('fetch failed: {}'.format(e))
        sys.exit(1)

    print('status: {}'.format(json.dumps(cur, ensure_ascii=False)))

    if last is None:
        save_state(cur)
        send_tg(
            '[IRON 充提监控已启动 · baseline]\n'
            'Gate IRON 状态：充币 {} / 提币 {} / 交易 {}\n'
            '监控频率：每 6 小时自动检查；状态一变立刻在本群报警。\n'
            '背景：2026-10-28 起 Gate/MEXC 应项目方要求暂停 IRON 充提（基金会 2026-04 进入维护模式，Devco 被 Coinbase 收购）。'.format(
                '关闭' if cur['deposit_disabled'] else '开放',
                '关闭' if cur['withdraw_disabled'] else '开放',
                '关闭' if cur['trade_disabled'] else '开放'))
        return

    if cur == last:
        print('no change')
        return

    changes = []
    for k in ('deposit_disabled', 'withdraw_disabled', 'trade_disabled'):
        if cur.get(k) != last.get(k):
            label = {'deposit_disabled': '充币', 'withdraw_disabled': '提币', 'trade_disabled': '交易'}[k]
            changes.append('{}: {} → {}'.format(
                label,
                '关闭' if last.get(k) else '开放',
                '关闭' if cur.get(k) else '开放'))

    alert = '[IRON 充提状态变更]\n' + '\n'.join(changes)
    if not cur['deposit_disabled']:
        alert += ('\n\n✅ Gate 充币已恢复！行动清单：\n'
                  '1) 先在 Gate APP 重新复制 IRON 充币地址+Memo（旧地址可能失效，勿用存档地址）\n'
                  '2) 在 Iron Fish Node App 导入 sg4070 旧账户（助记词）\n'
                  '3) 先转 1 IRON 小额测试，到账后再转余额\n'
                  '4) 到账后在场内卖成 USDT，再提 TRC20 到 TD1 地址')
    send_tg(alert)
    save_state(cur)
    print('change alerted')


if __name__ == '__main__':
    main()
