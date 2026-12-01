import sys
p = "/etc/nginx/conf.d/stonevast.conf"
with open(p) as f:
    c = f.read()
if "location ^~ /api/pearl/" in c:
    print("skip, pearl block already exists")
    sys.exit(0)
blk = """    location ^~ /api/pearl/ {
        proxy_pass http://127.0.0.1:8791;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header User-Agent $http_user_agent;
    }

"""
c2 = c.replace("    location ^~ /api/ {", blk + "    location ^~ /api/ {")
if c2 == c:
    print("ERROR: anchor 'location ^~ /api/ {' not found, no change made")
    sys.exit(1)
with open(p, "w") as f:
    f.write(c2)
print("ok, inserted pearl block %d times" % c2.count("location ^~ /api/pearl/"))
