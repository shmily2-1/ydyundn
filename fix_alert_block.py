import sys

sys.stdout.reconfigure(encoding="utf-8")
p = "panel.py"
s = open(p, encoding="utf-8").read()
start = s.index('            if do_send == "alert":')
end_marker = '                log.info("恢复通知发送 %s: ok=%s %s", key, ok, msg)\n'
end = s.index(end_marker, start) + len(end_marker)
new = r'''            if do_send == "alert":
                ver = "公众版" if edition == "public" else "政企版"
                if alert_type == "keepalive":
                    fail_txt = f"{keep_errors} 次"
                    if keep_rounds:
                        fail_txt += f"（第 {keep_rounds} 轮）"
                    content = (
                        "**移动云电脑 · 保活失败告警**\n"
                        f"> 账号：{label}（{username}）\n"
                        f"> 版本：{ver}\n"
                        f"> 类型：{keep_name}\n"
                        f"> 原因：{reason}\n"
                        f"> 失败次数：{fail_txt}\n"
                        f"> 时间：{_now_iso()}\n"
                        "> 面板：http://117.72.150.66:8088/"
                    )
                    ok, msg = send_wecom_markdown(content)
                    log.info("保活失败告警发送 %s: ok=%s %s", key, ok, msg)
                else:
                    content = (
                        "**移动云电脑 · 账号掉线告警**\n"
                        f"> 账号：{label}（{username}）\n"
                        f"> 版本：{ver}\n"
                        f"> 原因：{reason}\n"
                        f"> 时间：{_now_iso()}\n"
                        "> 面板：http://117.72.150.66:8088/"
                    )
                    ok, msg = send_wecom_markdown(content)
                    log.info("掉线告警发送 %s: ok=%s %s", key, ok, msg)
            elif do_send == "recover":
                ver = "公众版" if edition == "public" else "政企版"
                if recover_type == "keepalive":
                    content = (
                        "**移动云电脑 · 保活已恢复**\n"
                        f"> 账号：{label}（{username}）\n"
                        f"> 版本：{ver}\n"
                        "> 状态：保活已恢复正常\n"
                        f"> 时间：{_now_iso()}"
                    )
                else:
                    content = (
                        "**移动云电脑 · 账号已恢复**\n"
                        f"> 账号：{label}（{username}）\n"
                        f"> 版本：{ver}\n"
                        "> 状态：已重新登录，保活正常\n"
                        f"> 时间：{_now_iso()}"
                    )
                ok, msg = send_wecom_markdown(content)
                log.info("恢复通知发送 %s: ok=%s %s", key, ok, msg)
'''
s = s[:start] + new + s[end:]
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("alert block fixed")
