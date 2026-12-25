# Biên bản Gia Cố Toàn Diện Bề Mặt Tấn Công Mặt Ngoài (`SEC-EXT-HARDEN-001`)

- **Mã nhiệm vụ & Thay đổi:** `SEC-EXT-HARDEN-001` (`CHG-20261225-012`)
- **Ngày thực hiện:** `2026-12-25`
- **Các addon nâng cấp:** `tp_branding 20.0.2.15.1`, `tp_web_login 20.0.2.5.4`, `tp_api 20.0.1.2.2`, `tp_admin_delegation 20.0.3.3.4`

---

## 1. Bảng Đối Soát 5 Nhóm Lỗ Hổng Mặt Ngoài (Black-Box Perimeter) & Cơ Chế Khóa Chặt

| Hạng mục lỗ hổng mặt ngoài | Hiện trạng trước khi vá (`TDD RED`) | Cơ chế khắc phục gốc (`TDD GREEN`) | Test hồi quy tự động |
| --- | --- | --- | --- |
| **1. Tự đăng ký tự do `/tao-tai-khoan` (`/web/signup`) & Dò danh sách tài khoản (`Account Enumeration`)** | `auth_signup.invitation_scope = 'b2c'` trong DB cho phép khách vãng lai mở `/tao-tai-khoan` (`200`), dò `login` qua `?signup_email=...` và phân biệt tài khoản tồn tại hay không qua `POST /quen-mat-khau` (`Exception: No account found for this login`) | Migration `tp_web_login 20.0.2.5.4` chuyển `auth_signup.invitation_scope = 'b2b'`, khóa trong `ProtectedConfigParameter`; `BrandHome.web_auth_signup` trả cứng `404 NotFound` khi không có `token` mời nội bộ (kể cả nếu `b2c`); gỡ sạch `?signup_email=...`; `POST /quen-mat-khau` chạy trong `savepoint` luôn trả `200` với thông báo đồng nhất; chặn tài khoản `share/portal` gọi `/api/v1/me`, `/web/action/*`, `/web/dataset/*` | `TestSecExtHarden001Branding.test_01..03`, `TestSecExtHarden001Login.test_10` (`PASS`) |
| **2. Mù IP thật sau `Cloudflared` & Cookie `session_id` thiếu `Secure` / `SameSite=Lax` / `HSTS`** | Odoo 20 chỉ chạy `ProxyFix` khi có `X-Forwarded-Host` (mà `Cloudflared` không gửi) → mọi truy cập mang IP Docker `172.x.x.1` (nguy cơ khóa đăng nhập toàn công ty khi bị spam lỗi) và lõi Odoo `session.py:688` không gắn `Secure` cho `session_id` | WSGI middleware trong `tp_branding/controllers/external_hardening.py` ưu tiên `CF-Connecting-IP` (chống giả mạo `X-Forwarded-For`), khôi phục `wsgi.url_scheme = 'https'` từ `X-Forwarded-Proto`/`CF-Visitor`, tự động gắn `; Secure; SameSite=Lax` lên `Set-Cookie: session_id=...` và `Strict-Transport-Security: max-age=31536000` trên HTTPS | `TestSecExtHarden001Branding.test_06` (`PASS`) |
| **3. Brute-Force Xoay IP, Password Spraying & Mật khẩu Yếu** | `_assert_can_auth` mặc định chỉ đếm theo IP trong RAM 60s (xoay 12 IP dò 1 tài khoản không bị chặn) và chưa chặn đặt mật khẩu phổ biến (`123456`, `password`...) | Bổ sung bảng bền vững `tp_gioi_han_dang_nhap` (cursor độc lập không mất đếm khi rollback) giới hạn lũy tiến theo **cả 2 trục**: `ip:<ip>` (chống rải mật khẩu ngang 72 tài khoản) và `acct:<login>` (chống botnet xoay IP dò 1 tài khoản, không ảnh hưởng đồng nghiệp khác); bổ sung `_tp_validate_password_strength` trên `change_password` & `signup` | `TestSecExtHarden001Login.test_07..09`, `TestPasskeyFlow.test_native_cooldown_applies_and_is_explained` (`PASS`) |
| **4. Lộ Source Code Frontend (`.js`/`.xml`) & Fingerprint Phiên bản cho Khách Ẩn danh** | Khách chưa đăng nhập gọi được `/web/webclient/version_info` (lộ `20.0`), `/web/bundle/web.assets_web?debug=assets` (`200`), tải trực tiếp `/tp_*/static/src/*` & `*/static/tests/*` (`200`) và truyền `?mods=...` vào `/website/translations` | Ẩn số phiên bản trên `version_info`; chặn `404` cho khách ẩn danh trên `/web/bundle/*`, `/tp_*/static/src/*` và `*/static/tests/*` (giữ `200` cho ảnh thương hiệu & bundle `.min.{js,css}`); lọc chặt `mods` trên `/website/translations` & `/web/webclient/translations` | `TestSecExtHarden001Branding.test_04` (`PASS`) |
| **5. Khóa Canonical `Host` Header chống Tên miền Bóng / Host Poisoning** | Truy cập qua hostname cũ chưa xóa trên Tunnel hoặc `Host` header lạ vẫn vào được trang đăng nhập Production | Trong chế độ `TP_ENV_MODE=production`, chỉ cho phép `Host` khớp `web.base.url` (`tpdholding.vn`) hoặc loopback/container nội bộ (`127.0.0.1`, `localhost`, `tp-prod-odoo`); từ chối mọi `Host` lạ bằng `421 Misdirected Request` (`can_save=False`, `0` cookie) | `TestSecExtHarden001Branding.test_05` (`PASS`) |

---

## 2. Kết Quả Kiểm Thử Tự Động (`tp_tanphat_test`)

- **Static & Lint:** `ruff check custom_addons/tp_branding custom_addons/tp_web_login custom_addons/tp_api custom_addons/tp_admin_delegation --select E9,F,B007,B033` → **`0` lỗi**; `git diff --check` → **`0` lỗi**; Domain Gate → **`0` kết quả**.
- **Diễn tập Migration Lũy Đẳng (`2×`):** Nâng cấp `-u tp_admin_delegation,tp_api,tp_web_login,tp_branding` 2 lần liên tiếp đạt `exit code = 0`.
- **TDD RED → GREEN & Regression Suite:**
  - Pha RED trước vá: tái hiện thực tế các lỗ hổng mặt ngoài (`RED_PHASE_EXIT=1`).
  - Pha GREEN + Hồi quy sau vá (`--test-tags=tp_sec_ext_001,tp_sec_qa_001,/tp_branding,/tp_web_login,/tp_api`): **`90 / 90 tests PASS` (`0 failed, 0 errors`)** trên 8 phân hệ kiểm thử (`tp_branding` 66, `tp_web_login` 32, `web` 6, `tp_enterprise_ops` 6, `tp_request` 5, `tp_hr_attendance` 4, `tp_personal_tools` 4, `tp_admin_delegation` 3).

---

## 3. Biên Nhận Phát Hành DEV (`127.0.0.1:8079`) & PRODUCTION (`https://tpdholding.vn`)

- **DEV/REVIEW (`127.0.0.1:8079`, `tp_tanphat_review`):** nâng cấp sạch 4 module (`tp_branding 20.0.2.15.1`, `tp_web_login 20.0.2.5.4`, `tp_api 20.0.1.2.2`, `tp_admin_delegation 20.0.3.3.4`), `auth_signup.invitation_scope = 'b2b'`, bảng `tp_gioi_han_dang_nhap` hoạt động, `/tao-tai-khoan` `404`, `/web/bundle/web.assets_web` `404`, `/tp_branding/static/src/brand_urls.js` `404`, `/tp_branding/static/img/icon-192.png` `200`.
- **PRODUCTION (`https://tpdholding.vn`, `rel-20261225-005` & tinh chỉnh `serve_static` `rel-20261225-006`, `USER-STANDING-20261208-TPD-AUTO`):**
  - Sao lưu trước nâng cấp schema `rel-20261225-005`: `C:\TANPHAT-backups\prod-env\20261225T133012` (`dump_bytes=10,764,034`, `dump_sha256=DC49F3D331F610830C4B756DC0FDB5277BBDEDD5880C11BBA3B9077FCD03D9DA`, `toc_lines=16,730`, `filestore_sha256=CD8008F114C671676EF1834D570374EE678B495B31ACF122408D389970F4D73E`).
  - Tinh chỉnh `CHG-20261225-013` (`rel-20261225-006`): bỏ gọi `enforce_production_canonical_host` trong `serve_static` (nơi Odoo chưa mở `req.env`) để ảnh/icon thương hiệu tĩnh không qua cache luôn trả `200 OK` trên `Host: tpdholding.vn`, trong khi `/tp_*/static/src/*` & `*/static/tests/*` trả đúng `404` cho khách ẩn danh và `IrHttp._pre_dispatch` vẫn chặn `421` cho mọi `Host` bóng trên các route ứng dụng.
  - Đối soát dữ liệu `PRE == POST` khớp tuyệt đối 100% (`emp_active=46`, `res_users=72`, `tp_request=54`, `att_days=2023`, `partners=393`, `equipment=57`, `calendar_event=4`, `passkeys=1`, `auth_signup.invitation_scope='b2b'`, `tp_gioi_han_dang_nhap` active, `PROD_ERR_COUNT=0`).
