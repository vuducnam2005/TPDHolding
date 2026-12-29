# Biên bản nghiệm thu `ORG-ORDER-AND-FORGOT-PWD-REQ-001` (`CHG-20261229-003`)

- **Mã nhiệm vụ:** `ORG-ORDER-AND-FORGOT-PWD-REQ-001` (gồm `AUTH-RESET-REQUEST-001`)
- **Ngày thực hiện:** `2026-12-29`
- **Phạm vi module:**
  - `tp_organization` `20.0.3.2.0`
  - `tp_hr_workspace` `20.0.2.1.3`
  - `tp_web_login` `20.0.2.6.0`
  - `tp_branding` `20.0.2.16.0`
  - `tp_admin_delegation` `20.0.3.3.6`
  - `tp_request` `20.0.3.0.0`
- **Ủy quyền phát hành Production:** `USER-STANDING-20261208-TPD-AUTO`

---

## 1. Tóm tắt thay đổi đã triển khai

### Hạng mục 1 — Tinh chỉnh Sơ đồ tổ chức & thứ tự Công ty thành viên
1. **Gỡ tiêu đề thừa trên Sơ đồ tổ chức:**
   - Xóa thẻ `<h2>Các Công ty thành viên trực thuộc (<t t-out="this.state.data.subsidiary_groups.length"/>)</h2>` tại `custom_addons/tp_hr_workspace/static/src/org_chart/org_chart.xml`.
   - Giữ huy hiệu `KHỐI CÔNG TY THÀNH VIÊN` gọn gàng và căn chỉnh khoảng cách đầu khối trong `custom_addons/tp_hr_workspace/static/src/org_chart/org_chart.scss`.
2. **Đổi thứ tự Công ty thành viên đồng bộ toàn hệ thống (`Công nghệ` → `TACICO` → `XN22.12`):**
   - Cập nhật `CANONICAL_SUBSIDIARIES` trong `custom_addons/tp_organization/models/subsidiary.py` (`CONG_NGHE=10`, `TACICO=20`, `XN22.12=30`).
   - Thêm hàm idempotent `_tp_sync_canonical_subsidiary_sequences()` và migration `custom_addons/tp_organization/migrations/20.0.3.2.0/post-migrate.py` cập nhật trực tiếp bản ghi `tp.subsidiary` hiện có trong DB.

### Hạng mục 2 — Luồng “Quên mật khẩu” gửi thẳng Request cho Admin hệ thống (`AUTH-RESET-REQUEST-001`)
1. **Trang `/dang-nhap` & `/quen-mat-khau` (`tp_web_login`, `tp_branding`):**
   - Luôn mở liên kết `Quên mật khẩu?` trên `/dang-nhap` và popup `identitycheck.xml` dẫn tới `/quen-mat-khau`; chuẩn hóa cấu hình `auth_signup.reset_password = True` qua migration `tp_web_login/migrations/20.0.2.6.0/post-migrate.py` và `BrandHome.get_auth_signup_config()`.
   - Thiết kế lại form `/quen-mat-khau` (`Yêu cầu cấp lại mật khẩu`): 3 trường (`login`, `contact_info`, `note`), tuyệt đối không có ô nhập mật khẩu, responsive `360px–1920px`, `font-size: 16px` trên mobile.
2. **5 rào chắn bảo mật trên `POST /quen-mat-khau`:**
   - **Zero Account Enumeration:** trả cùng `HTTP 200` và cùng thông báo xác nhận cho mọi tài khoản (tồn tại, không tồn tại, bị khóa, Portal, Admin tối cao, gửi trùng, vượt rate-limit).
   - **Rate-limiting & Deduplication:** dùng `Users._tp_check_password_reset_rate_limit(login)` trên `tp_gioi_han_dang_nhap` (IP thật + login) và khóa `pg_advisory_xact_lock` + `FOR UPDATE` chống tạo trùng phiếu đang chờ (lần gửi lặp ghi nhận lịch sử nhắc lại).
   - **Bảo vệ Admin tối cao (`DEC-062`, `DEC-076`):** không sinh phiếu cho `base.user_admin` / `group_supreme_admin`, tài khoản khóa hoặc tài khoản Portal.
   - **Chống XSS & Injection:** cắt độ dài, loại bỏ ký tự điều khiển và render thoát ký tự an toàn bằng QWeb `t-out`.
   - **0 Email SMTP:** bỏ hoàn toàn gọi `Users.sudo().reset_password(login)`; `0` bản ghi `mail.mail`.
3. **Phiếu `tp.request` (`AUTH_PASSWORD_RESET`), phân quyền & Chuông realtime (`tp_request`):**
   - Khởi tạo loại đề nghị `AUTH_PASSWORD_RESET` (`handler_kind='password_reset'`, migration `20.0.3.0.0/post-migrate.py`), ẩn khỏi luồng tạo đơn thủ công của nhân viên.
   - Khóa quyền xem tại `tp_request/security/ir.access.csv`: loại trừ `handler_kind='password_reset'` khỏi `group_request_manager`, `group_full_admin` và `base.group_system` chung; chỉ **Admin hệ thống** (`group_original_admin`) và chính nhân sự (khi đăng nhập lại) xem được.
   - Đẩy thông báo hộp thư nội bộ (`mail.notification` inbox) + kênh realtime `bus_service` (`tp_request/updated`) ngay khi sinh phiếu.
4. **Hành động `Đặt lại mật khẩu & Hoàn tất` của Admin (`tp_request`, `tp_web_login`, `tp_admin_delegation`):**
   - Màn chi tiết `/app/de-nghi/ho-so/<id>` hiển thị thẻ nhân sự & tài khoản đầy đủ, nút `Đặt lại mật khẩu & Hoàn tất` và `Từ chối yêu cầu` (bắt buộc lý do).
   - Kiểm tra `@check_identity` (TTL `600s`) trước khi mở hộp thoại OWL `TpRequestPasswordResetDialog` (`InlineErrors` + `saveError`, `0` toast `danger`, nút `Tạo mật khẩu ngẫu nhiên an toàn` & `Sao chép`).
   - Thực thi nguyên tử trong 1 savepoint (`action_complete_password_reset`): kiểm quyền chặt (`DEC-062`/`DEC-076`, cấm tự reset, cấm chạm Admin tối cao), kiểm độ mạnh mật khẩu (`_tp_validate_password_strength`), đổi mật khẩu qua `_change_password`, vô hiệu hóa mọi phiên cũ (`_tp_invalidate_user_sessions`), ghi `tp.hr.employee.audit` (`action='password_reset'`, không lưu mật khẩu) và hoàn tất phiếu đề nghị.

---

## 2. Kết quả kiểm tra tĩnh (Local Worktree)

- `py_compile`: **19/19 PASS**
- `ruff check --select E9,F,B`: **0 lỗi** trên toàn bộ tệp chỉnh sửa & tạo mới
- XML parse: **7/7 PASS**
- `node --check`: **2/2 PASS**
- `libsass`: **2/2 PASS** (`org_chart.scss`, `request.scss`)
- `git diff --check`: **PASS**

---

## 3. Kiểm chứng DEV (`http://127.0.0.1:8079`) & Phát hành Production (`https://tpdholding.vn`)

*(Sẽ được cập nhật đầy đủ số liệu thực chạy sau khi triển khai DEV, chạy Odoo unit tests, Playwright E2E và phát hành Production `rel-20261229-002`.)*
