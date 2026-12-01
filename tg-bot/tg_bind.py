#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""StoneVast TG Bot /bind 自动绑定（stdlib only）

在官方群发:  /bind <推荐码> <挖矿地址>
  - 推荐码: SV-XXXXXXXX / N-XXXXXXXX / 官方码 SV-STONEVAST
  - 挖矿地址: prl1... (Pearl) / 0x40位hex (ETH系) / 4开头95位 (门罗)

绑定结果写入 /www/wwwroot/stonevast_data/users.json:
  新建 uid sv_XXXXXX, invited_by=推荐码对应 uid, 上级 direct[] 追加。
幂等: 同一 telegram 用户重复绑定同地址=更新; 换地址=拒绝(一人一节点)。
"""
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
TOKEN = open(os.path.join(BASE, 'token.txt')).read().strip()
CHAT_ID = open(os.path.join(BASE, 'chat_id.txt')).read().strip()
USERS = '/www/wwwroot/stonevast_data/users.json'
STATE = os.path.join(BASE, 'bind_state.json')

CODE_RE = re.compile(r'^(SV-[A-Z0-9]{2,16}|N-[A-Z0-9]{2,16})$')
ADDR_PEARL = re.compile(r'^prl1[a-z0-9]{20,120}$')
ADDR_HEX = re.compile(r'^0x[0-9a-fA-F]{40}$')
ADDR_XMR = re.compile(r'^4[0-9A-HJ-NP-Za-km-z]{94}$')


def api(method, params):
    url = 'https://api.telegram.org/bot{}/{}'.format(TOKEN, method)
    req = urllib.request.Request(url, data=urllib.parse.urlencode(params).encode('utf-8'))
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode('utf-8'))


def send(chat_id, text):
    try:
        api('sendMessage', {'chat_id': chat_id, 'text': text,
                            'disable_web_page_preview': 'true'})
    except Exception as e:
        sys.stderr.write('send failed: {}\n'.format(e))


def load_users():
    with open(USERS, 'r', encoding='utf-8') as f:
        return json.load(f)


def save_users(users):
    bak = USERS + '.bak-bind'
    with open(USERS, 'r', encoding='utf-8') as f:
        prev = f.read()
    with open(bak, 'w', encoding='utf-8') as f:
        f.write(prev)
    tmp = USERS + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(users, f, ensure_ascii=False, indent=2)
    os.replace(tmp, USERS)


def resolve_inviter(users, code):
    """按 official_code -> invite_code -> key_used 顺序解析推荐码"""
    for uid, u in users.items():
        if u.get('official_code') == code:
            return uid, u
    for uid, u in users.items():
        if u.get('invite_code') == code or u.get('key_used') == code:
            return uid, u
    return None, None


def next_uid(users):
    max_n = 0
    for uid in users:
        m = re.match(r'^sv_(\d+)$', uid)
        if m:
            max_n = max(max_n, int(m.group(1)))
    return 'sv_{:06d}'.format(max_n + 1)


def next_invite_code(users):
    import random
    while True:
        code = 'N-' + ''.join(random.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789')
                              for _ in range(8))
        if not any(u.get('invite_code') == code for u in users.values()):
            return code


def handle_bind(msg):
    chat = str(msg['chat']['id'])
    tg_uid = str(msg['from']['id'])
    name = (msg['from'].get('first_name') or '') + ' ' + (msg['from'].get('last_name') or '')
    text = (msg.get('text') or '').strip()
    if chat != CHAT_ID:
        send(chat, '仅官方群可用：{}'.format('https://t.me/+ES7qp-bOLURjM2I1'))
        return
    parts = text.split()
    if len(parts) != 3:
        send(chat, '格式：/bind <推荐码> <挖矿地址>\n推荐码如 SV-XXXXXXXX（领码: stonevast.com/referral.html）\n挖矿地址如 prl1... 或 0x...')
        return
    code = parts[1].upper()
    addr = parts[2]
    if not CODE_RE.match(code):
        send(chat, '推荐码格式不对：应为 SV- 或 N- 开头（如 SV-STONEVAST）。')
        return
    if not (ADDR_PEARL.match(addr) or ADDR_HEX.match(addr) or ADDR_XMR.match(addr)):
        send(chat, '挖矿地址格式不对：支持 prl1... / 0x40位hex / 门罗4开头95位。')
        return
    users = load_users()
    inviter_uid, inviter = resolve_inviter(users, code)
    if inviter_uid is None:
        send(chat, '推荐码 {} 未找到，请核对后重试。'.format(code))
        return
    # 幂等检查: 同 tg 用户已绑定
    for uid, u in users.items():
        if u.get('tg_uid') == tg_uid:
            if u.get('wallet') == addr:
                save_users(users)
                send(chat, '你已绑定过，无需重复：\n节点 {} 挂靠在 {} 名下，返佣规则已生效。'.format(uid, inviter_uid))
            else:
                send(chat, '你的 TG 账号已绑定节点 {}，不能更换挖矿地址（一人一节点）。如需修改请联系管理员。'.format(uid))
            return
    # 新节点
    uid = next_uid(users)
    users[uid] = {
        'uid': uid,
        'created': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'tg_uid': tg_uid,
        'tg_name': name.strip(),
        'key_used': code,
        'key_type': 'R',
        'invited_by': inviter_uid,
        'invite_code': next_invite_code(users),
        'rate': 0.05,
        'wallet': addr,
        'role': 'user',
        'direct': [],
    }
    inviter.setdefault('direct', [])
    if uid not in inviter['direct']:
        inviter['direct'].append(uid)
    save_users(users)
    send(chat, '✅ 绑定成功！\n你的节点：{}\n挂靠上级：{}\n挖矿地址：{}\n下次矿池到账结算开始计返（一级 35% Alpha / 5% 普通，多级逐级减半）。\n你的专属邀请码：{}'.format(
        uid, inviter_uid, addr, users[uid]['invite_code']))


def mask(addr):
    if len(addr) <= 12:
        return addr
    return addr[:8] + '…' + addr[-6:]


def handle_my(msg):
    chat = str(msg['chat']['id'])
    tg_uid = str(msg['from']['id'])
    users = load_users()
    mine = None
    for uid, u in users.items():
        if u.get('tg_uid') == tg_uid:
            mine = (uid, u)
            break
    if mine is None:
        send(chat, '你还没绑定。\n发 /bind <推荐码> <挖矿地址> 完成绑定（领码: stonevast.com/referral.html）')
        return
    uid, u = mine
    kids = u.get('direct') or []
    send(chat, '📋 你的返佣档案\n节点：{}\n挂靠上级：{}\n你的邀请码：{}\n挖矿地址：{}\n直接下级：{} 个\n\n下一轮矿池到账结算开始计返。'.format(
        uid, u.get('invited_by', '无（链顶）'), u.get('invite_code', '-'), mask(u.get('wallet', '-')), len(kids)))


def handle_code(msg):
    chat = str(msg['chat']['id'])
    send(chat, '🎫 推荐码领取\n\n官方主码：SV-STONEVAST\n专属码领取页（打开自动生成+复制）：stonevast.com/referral.html\n\n绑定：/bind <推荐码> <挖矿地址>')


def handle_stats(msg):
    chat = str(msg['chat']['id'])
    users = load_users()
    total = len(users)
    bound = sum(1 for u in users.values() if u.get('tg_uid'))
    top = None
    for uid, u in users.items():
        if u.get('official_code') == 'SV-STONEVAST':
            top = (uid, u)
            break
    kids = len(top[1].get('direct') or []) if top else 0
    send(chat, '📊 StoneVast 返佣网络\n总节点：{}（已绑 TG：{}）\n官方主码下级：{} 个\n\n绑定后每轮矿池到账自动多级结算。\n领码：stonevast.com/referral.html'.format(
        total, bound, kids))


def main():
    offset = 0
    if os.path.exists(STATE):
        try:
            offset = int(json.load(open(STATE))['offset'])
        except Exception:
            offset = 0
    while True:
        try:
            res = api('getUpdates', {'offset': offset, 'timeout': 25,
                                     'allowed_updates': json.dumps(['message'])})
            for upd in res.get('result', []):
                offset = upd['update_id'] + 1
                msg = upd.get('message')
                if not msg:
                    continue
                # 新成员入群自动欢迎 + 引导绑定
                newbies = msg.get('new_chat_members') or []
                if newbies and str(msg['chat']['id']) == CHAT_ID:
                    for m in newbies:
                        if m.get('is_bot'):
                            continue
                        nm = (m.get('first_name') or '') + ' ' + (m.get('last_name') or '')
                        send(msg['chat']['id'], '👋 欢迎 {} 加入 StoneVast 石广官方群！\n\n这里是公开挖矿社区：GPU 挖 Pearl + CPU 挖门罗，数据链上可查，先测算再启动。\n\n🎁 推荐返佣已上线：一级 35%（Alpha）无限多级，下级每天保底正收益。\n\n两步开始：\n1) 领推荐码 → stonevast.com/referral.html\n2) 群里发 /bind 推荐码 挖矿地址 自动挂链\n\n有问题直接群里问。'.format(nm.strip()))
                    continue
                if not msg.get('text'):
                    continue
                text = msg['text'].strip()
                if text.startswith('/bind') or text.startswith('/bind@'):
                    handle_bind(msg)
                elif text.startswith('/my'):
                    handle_my(msg)
                elif text.startswith('/code'):
                    handle_code(msg)
                elif text.startswith('/stats'):
                    handle_stats(msg)
                elif text.startswith('/start') or text.startswith('/help'):
                    if str(msg['chat']['id']) == CHAT_ID:
                        send(msg['chat']['id'], 'StoneVast 机器人命令\n/bind <推荐码> <挖矿地址> — 绑定返佣\n/my — 查看我的返佣档案\n/code — 领取推荐码\n/stats — 返佣网络统计\n\n领码页：stonevast.com/referral.html')
                    else:
                        send(msg['chat']['id'], 'StoneVast 绑定机器人\n加入官方群使用：https://t.me/+ES7qp-bOLURjM2I1\n用法：/bind <推荐码> <挖矿地址>\n领码：stonevast.com/referral.html')
            with open(STATE, 'w') as f:
                json.dump({'offset': offset}, f)
        except Exception as e:
            sys.stderr.write('loop error: {}\n'.format(e))
            time.sleep(5)


if __name__ == '__main__':
    main()
