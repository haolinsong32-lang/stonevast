#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 给 stonevast.conf 插入 /api/pay/ 反代规则（幂等）
import io
import sys

CONF = "/etc/nginx/conf.d/stonevast.conf"

BLOCK = """    location ^~ /api/pay/ {
        proxy_pass http://127.0.0.1:8795;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header User-Agent $http_user_agent;
    }

"""

with io.open(CONF, "r", encoding="utf-8") as f:
    s = f.read()

if "/api/pay/" in s:
    print("already patched")
    sys.exit(0)

anchor = "    location ^~ /api/kas/"
n = s.count(anchor)
if n == 0:
    print("ANCHOR NOT FOUND")
    sys.exit(1)

s = s.replace(anchor, BLOCK + anchor)
with io.open(CONF, "w", encoding="utf-8") as f:
    f.write(s)
print("patched %d block(s)" % n)
