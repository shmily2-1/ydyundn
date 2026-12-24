import sys

sys.stdout.reconfigure(encoding="utf-8")

# ============================================================ public account_runtime.py
p = "vendor/public/web/account_runtime.py"
s = open(p, encoding="utf-8").read()
orig = s

helper_marker = "class AccountRuntime:\n"
assert helper_marker in s
helpers = '''def _extract_cloud_users(info: Any) -> list[dict]:
    """从 /user/getLoginUserInfo 响应中提取移动云账号用户名列表。"""
    users: list[dict] = []
    if isinstance(info, dict):
        for u in info.get("userInfoList") or []:
            if not isinstance(u, dict):
                continue
            name = str(u.get("userName") or "").strip()
            if not name:
                continue
            users.append({
                "userName": name,
                "userTypeName": str(u.get("userTypeName") or ""),
                "tenantName": str(u.get("tenantName") or ""),
                "userId": str(u.get("userId") or ""),
            })
    return users


def _pick_cloud_username(users: list[dict], edition: str = "public") -> str:
    """优先选择对应版本的用户名（公众版/政企版）；没有匹配则回退全部。"""
    pref = "公众版" if edition == "public" else "政企版"
    names: list[str] = []
    for u in users:
        if pref in str(u.get("userTypeName") or ""):
            n = str(u.get("userName") or "").strip()
            if n and n not in names:
                names.append(n)
    if not names:
        for u in users:
            n = str(u.get("userName") or "").strip()
            if n and n not in names:
                names.append(n)
    return " / ".join(names)


'''
s = s.replace(helper_marker, helpers + helper_marker, 1)

# methods before public_meta
old = """    # ------------------------------------------------------------------ public views
    def public_meta(self) -> dict:
        cfg = self._cfg"""
new = """    # ------------------------------------------------------------------ cloud username
    def _store_cloud_users(self, users: list[dict]) -> str:
        name = _pick_cloud_username(users, "public")
        with self._lock:
            self._cfg["cloud_users"] = users
            self._cfg["cloud_username"] = name
            self._save_cfg()
        return name

    def _populate_cloud_user(self, http: EcloudHttpUtil | None = None) -> None:
        try:
            info = login.get_user_info(http or self.get_http())
            users = _extract_cloud_users(info)
            if users:
                self._store_cloud_users(users)
        except Exception:
            pass

    def refresh_user_info(self) -> dict:
        if not self._cfg.get("access_token"):
            return {"ok": False, "error": "未登录"}
        try:
            info = login.get_user_info(self.get_http())
        except Exception as e:
            return {"ok": False, "error": f"获取用户名失败: {str(getattr(e, 'message', e))[:160]}"}
        users = _extract_cloud_users(info)
        if not users:
            return {"ok": False, "error": "接口未返回用户名"}
        name = self._store_cloud_users(users)
        return {"ok": True, "cloud_username": name, "cloud_users": users}

    # ------------------------------------------------------------------ public views
    def public_meta(self) -> dict:
        cfg = self._cfg"""
assert old in s
s = s.replace(old, new, 1)

old = '''            "username": self._username or cfg.get("username") or "",
            "logged_in": logged_in,'''
new = '''            "username": self._username or cfg.get("username") or "",
            "cloud_username": str(cfg.get("cloud_username") or ""),
            "cloud_users": cfg.get("cloud_users") or [],
            "logged_in": logged_in,'''
assert old in s
s = s.replace(old, new, 1)

# hooks in login success / verify_sms success
old = """            if result["status"] == login.LoginResult.SUCCESS:
                token = result["access_token"]
                self.set_token(token)
                self.log("INFO", "登录成功", to_global=False)"""
new = """            if result["status"] == login.LoginResult.SUCCESS:
                token = result["access_token"]
                self.set_token(token)
                self._populate_cloud_user(http)
                self.log("INFO", "登录成功", to_global=False)"""
assert old in s
s = s.replace(old, new, 1)

old = """        if r.get("status") == login.LoginResult.SUCCESS:
            token = r["access_token"]
            self.set_token(token)
            with self._lock:
                self._login_code = None"""
new = """        if r.get("status") == login.LoginResult.SUCCESS:
            token = r["access_token"]
            self.set_token(token)
            self._populate_cloud_user(http)
            with self._lock:
                self._login_code = None"""
assert old in s
s = s.replace(old, new, 1)

assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("public account_runtime patched")

# ============================================================ public accounts_routes.py
p = "vendor/public/web/accounts_routes.py"
s = open(p, encoding="utf-8").read()
orig = s
old = '''    @app.route("/api/accounts/<account_id>/desktops", methods=["GET"])
    def api_accounts_desktops(account_id: str):'''
new = '''    @app.route("/api/accounts/<account_id>/refresh-user-info", methods=["POST"])
    def api_accounts_refresh_user_info(account_id: str):
        acc, err = _acc_or_404(account_id)
        if err:
            return err
        result = acc.refresh_user_info()
        status = 200 if result.get("ok") else 400
        return jsonify({**result, "account": acc.public_meta()}), status

    @app.route("/api/accounts/<account_id>/desktops", methods=["GET"])
    def api_accounts_desktops(account_id: str):'''
assert old in s
s = s.replace(old, new, 1)
assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("public accounts_routes patched")

# ============================================================ panel.py
p = "panel.py"
s = open(p, encoding="utf-8").read()
orig = s

old = '''def _err_text(err) -> str:
    return getattr(err, "message", None) or str(err) or err.__class__.__name__
'''
new = '''def _err_text(err) -> str:
    return getattr(err, "message", None) or str(err) or err.__class__.__name__


def _extract_cloud_users(info) -> list[dict]:
    """从 /user/getLoginUserInfo 响应中提取移动云账号用户名列表。"""
    users: list[dict] = []
    if isinstance(info, dict):
        for u in info.get("userInfoList") or []:
            if not isinstance(u, dict):
                continue
            name = str(u.get("userName") or "").strip()
            if not name:
                continue
            users.append({
                "userName": name,
                "userTypeName": str(u.get("userTypeName") or ""),
                "tenantName": str(u.get("tenantName") or ""),
                "userId": str(u.get("userId") or ""),
            })
    return users


def _pick_cloud_username(users: list[dict], edition: str = "enterprise") -> str:
    pref = "公众版" if edition == "public" else "政企版"
    names: list[str] = []
    for u in users:
        if pref in str(u.get("userTypeName") or ""):
            n = str(u.get("userName") or "").strip()
            if n and n not in names:
                names.append(n)
    if not names:
        for u in users:
            n = str(u.get("userName") or "").strip()
            if n and n not in names:
                names.append(n)
    return " / ".join(names)
'''
assert old in s
s = s.replace(old, new, 1)

# EntAccount.refresh_user_info methods right before public meta
old = '''    # ------------------------------------------------------------------ public meta
    def public_meta(self) -> dict:
        with self._lock:
            m = self._meta'''
new = '''    # ------------------------------------------------------------------ cloud username
    def refresh_user_info(self) -> dict:
        if not self._meta.get("access_token"):
            return {"ok": False, "error": "未登录"}
        http = self.get_http()
        try:
            info = http.post("/user/getLoginUserInfo")
        except Exception as e:
            return {"ok": False, "error": f"获取用户名失败: {_err_text(e)[:160]}"}
        users = _extract_cloud_users(info)
        if not users:
            return {"ok": False, "error": "接口未返回用户名"}
        name = _pick_cloud_username(users, "enterprise")
        with self._lock:
            self._meta["cloud_users"] = users
            self._meta["cloud_username"] = name
            self._meta["updated_at"] = _now_iso()
            self.mgr.save()
        return {"ok": True, "cloud_username": name, "cloud_users": users}

    def _populate_cloud_user(self) -> None:
        try:
            self.refresh_user_info()
        except Exception:
            pass

    # ------------------------------------------------------------------ public meta
    def public_meta(self) -> dict:
        with self._lock:
            m = self._meta'''
assert old in s
s = s.replace(old, new, 1)

old = '''                "username": m.get("username") or "",
                "logged_in": bool(m.get("access_token")),'''
new = '''                "username": m.get("username") or "",
                "cloud_username": m.get("cloud_username") or "",
                "cloud_users": m.get("cloud_users") or [],
                "logged_in": bool(m.get("access_token")),'''
assert old in s
s = s.replace(old, new, 1)

# hook EntAccount.login success
old = '''            self.set_token(token)
            with self._lock:
                self._login_type = ""
                self._mobile = ""
                self._login_code = None
            self.log("INFO", "登录成功")'''
new = '''            self.set_token(token)
            with self._lock:
                self._login_type = ""
                self._mobile = ""
                self._login_code = None
            self._populate_cloud_user()
            self.log("INFO", "登录成功")'''
assert old in s
s = s.replace(old, new, 1)

# hook EntAccount.verify_sms success
old = '''            self.set_token(token)
            with self._lock:
                self._login_type = ""
                self._mobile = mobile
                self._login_code = None
            self.log("INFO", "短信验证成功，已登录")'''
new = '''            self.set_token(token)
            with self._lock:
                self._login_type = ""
                self._mobile = mobile
                self._login_code = None
            self._populate_cloud_user()
            self.log("INFO", "短信验证成功，已登录")'''
assert old in s
s = s.replace(old, new, 1)

# enterprise refresh route
old = '''@app.route("/api/e/accounts/<aid>/desktops", methods=["GET"])
@require_auth
def e_accounts_desktops(aid: str):'''
new = '''@app.route("/api/e/accounts/<aid>/refresh-user-info", methods=["POST"])
@require_auth
def e_accounts_refresh_user_info(aid: str):
    acc, err = _e_acc_or_err(aid)
    if err:
        return err
    result = acc.refresh_user_info()
    return jsonify({**result, "account": acc.public_meta()}), (200 if result.get("ok") else 400)


@app.route("/api/e/accounts/<aid>/desktops", methods=["GET"])
@require_auth
def e_accounts_desktops(aid: str):'''
assert old in s
s = s.replace(old, new, 1)

assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("panel.py patched")

# ============================================================ app.js
p = "static/app.js"
s = open(p, encoding="utf-8").read()
orig = s

old = """  function desktopInfoOf(a) { return state.desktopInfo[keyOf(a)] || {}; }"""
new = """  function desktopInfoOf(a) { return state.desktopInfo[keyOf(a)] || {}; }

  function cloudUsersTitle(a) {
    const list = Array.isArray(a.cloud_users) ? a.cloud_users : [];
    if (!list.length) return a.cloud_username || '';
    return list.map((u) => `${u.userName || ''}${u.userTypeName ? '（' + u.userTypeName + '）' : ''}`).join(' / ');
  }"""
assert old in s
s = s.replace(old, new, 1)

old = """        <div class="info-row">
          <span class="k">账号用户名</span><span class="v mono">${esc(a.username || '—')}</span>
        </div>"""
new = """        <div class="info-row">
          <span class="k">登录账号</span><span class="v mono">${esc(a.username || '—')}</span>
        </div>

        <div class="info-row">
          <span class="k">账号用户名</span><span class="v mono" title="${esc(cloudUsersTitle(a))}">${esc(a.cloud_username || '—')}</span>
          ${logged ? '<button class="btn btn-sm" data-act="refresh-user">刷新</button>' : ''}
        </div>"""
assert old in s
s = s.replace(old, new, 1)

# openDetail auto-refresh username
old = """    if (acc.logged_in && !Object.keys(desktopInfoOf(acc)).length && !state.desktopCache.get(key)) {
      syncDesktopInfo(acc, acc.instance_id || '').then(() => {
        if (state.detailKey === key) renderDetail();
      }).catch(() => {});
    }
  }"""
new = """    if (acc.logged_in && !Object.keys(desktopInfoOf(acc)).length && !state.desktopCache.get(key)) {
      syncDesktopInfo(acc, acc.instance_id || '').then(() => {
        if (state.detailKey === key) renderDetail();
      }).catch(() => {});
    }
    if (acc.logged_in && !acc.cloud_username) {
      doRefreshUserInfo(acc, null, true).catch(() => {});
    }
  }"""
assert old in s
s = s.replace(old, new, 1)

# add doRefreshUserInfo near doListDesktops
old = """  async function doListDesktops(acc, btn) {"""
new = """  async function doRefreshUserInfo(acc, btn, silent = false) {
    const key = keyOf(acc);
    const path = acc.edition === 'public'
      ? `/api/p/accounts/${encodeURIComponent(acc.id)}/refresh-user-info`
      : `/api/e/accounts/${encodeURIComponent(acc.id)}/refresh-user-info`;
    const work = async () => {
      const r = await api(path, { method: 'POST', body: {} });
      if (r && r.ok) {
        if (r.account) {
          const idx = state.accounts.findIndex((x) => keyOf(x) === key);
          if (idx >= 0) {
            state.accounts[idx] = { ...state.accounts[idx], ...r.account, edition: acc.edition };
            state.lastSnap = JSON.stringify(state.accounts);
          }
        }
        if (state.detailKey === key) renderDetail();
        if (!silent) toast('账号用户名已刷新', 'ok');
      } else if (!silent) {
        toast(`刷新用户名失败: ${(r && r.error) || '未知错误'}`, 'err', 5000);
      }
      return r;
    };
    return btn ? runBtn(btn, work) : work();
  }

  async function doListDesktops(acc, btn) {"""
assert old in s
s = s.replace(old, new, 1)

old = """    else if (act === 'login') doLogin(acc, btn);
    else if (act === 'desktops') doListDesktops(acc, btn);"""
new = """    else if (act === 'login') doLogin(acc, btn);
    else if (act === 'refresh-user') doRefreshUserInfo(acc, btn);
    else if (act === 'desktops') doListDesktops(acc, btn);"""
assert old in s
s = s.replace(old, new, 1)

assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("app.js patched")
