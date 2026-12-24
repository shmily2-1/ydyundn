import paramiko, os, sys

sys.stdout.reconfigure(encoding="utf-8")
HOST = "117.72.150.66"
PW = os.environ["SRV_PW"]
base = r"C:\Users\Administrator\.zcode\workspace\draft-7f35046f-48ff-42be-9efc-8c08e9c3a1fb\work\ecloud-panel"
c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
c.connect(HOST, username="root", password=PW, timeout=20, banner_timeout=20)

files = [
    "panel.py",
    "vendor/enterprise/desktop_list.py",
    "vendor/public/desktop_list.py",
    "vendor/public/web/account_runtime.py",
    "templates/index.html",
    "static/app.js",
    "static/style.css",
]

def run(cmd):
    stdin, stdout, stderr = c.exec_command(cmd, timeout=90)
    return stdout.read().decode("utf-8", "replace") + stderr.read().decode("utf-8", "replace")

# 远端备份（带时间戳）再上传
stamp = run("date +%Y%m%d-%H%M%S").strip()
bk = f"/opt/ecloud-panel/.bak-v2-{stamp}"
print("backup:", bk, run(f"mkdir -p {bk} && cd /opt/ecloud-panel && " + " && ".join(
    f"mkdir -p {bk}/{os.path.dirname(rel)} && cp -a {rel} {bk}/{rel}" for rel in files)).strip())

sftp = c.open_sftp()
for rel in files:
    sftp.put(base + "/" + rel, "/opt/ecloud-panel/" + rel)
    print("uploaded", rel)
sftp.close()
print(run("chmod 600 /opt/ecloud-panel/data/*.json 2>/dev/null; echo chmod-done"))
print(run("cd /opt/ecloud-panel && /opt/ecloud-panel/.venv/bin/python -m py_compile panel.py vendor/enterprise/desktop_list.py vendor/public/desktop_list.py vendor/public/web/account_runtime.py && echo remote-compile-ok"))
print(run("systemctl restart ecloud-public; sleep 4; systemctl restart ecloud-panel; sleep 5; systemctl is-active ecloud-public ecloud-panel; journalctl -u ecloud-panel -n 25 --no-pager | tail -20"))
c.close()
