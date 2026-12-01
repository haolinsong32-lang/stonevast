#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""StoneVast TG Bot sender (Python 3.6 stdlib only, no pip).

Usage:
  python3 tg_send.py --get-chat-id      # list all chats the bot can see
  python3 tg_send.py "message text"     # send message to chat in chat_id.txt
  echo "text" | python3 tg_send.py      # same, read from stdin

Files (same dir as this script):
  token.txt    bot token, chmod 600
  chat_id.txt  target group chat id
"""
import json
import os
import sys
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
TOKEN_FILE = os.path.join(BASE, 'token.txt')
CHAT_FILE = os.path.join(BASE, 'chat_id.txt')


def read(path):
    with open(path, 'r') as f:
        return f.read().strip()


def api(token, method, params):
    url = 'https://api.telegram.org/bot{}/{}'.format(token, method)
    data = urllib.parse.urlencode(params).encode('utf-8')
    req = urllib.request.Request(url, data=data)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode('utf-8'))


def get_chat_id(token):
    res = api(token, 'getUpdates', {})
    if not res.get('ok'):
        print(json.dumps(res, ensure_ascii=False))
        sys.exit(1)
    seen = set()
    for upd in res.get('result', []):
        for key in ('message', 'edited_message', 'channel_post',
                    'my_chat_member', 'chat_member'):
            obj = upd.get(key)
            if obj and 'chat' in obj:
                c = obj['chat']
                cid = c.get('id')
                if cid not in seen:
                    seen.add(cid)
                    print('chat_id={} type={} title={}'.format(
                        cid, c.get('type'),
                        c.get('title') or c.get('username') or ''))
                break
    if not seen:
        print('(no updates yet - send any message in the group, or re-add the bot)')


def main():
    token = read(TOKEN_FILE)

    if len(sys.argv) >= 2 and sys.argv[1] == '--get-chat-id':
        get_chat_id(token)
        return

    if len(sys.argv) > 1:
        text = ' '.join(sys.argv[1:]).strip()
    else:
        text = sys.stdin.read().strip()
    if not text:
        print('empty message, nothing sent')
        sys.exit(1)

    chat_id = read(CHAT_FILE)
    res = api(token, 'sendMessage', {
        'chat_id': chat_id,
        'text': text,
        'disable_web_page_preview': 'true',
    })
    ok = res.get('ok')
    print('ok={} message_id={}'.format(
        ok, (res.get('result') or {}).get('message_id')))
    if not ok:
        print(json.dumps(res, ensure_ascii=False))
        sys.exit(1)


if __name__ == '__main__':
    main()
