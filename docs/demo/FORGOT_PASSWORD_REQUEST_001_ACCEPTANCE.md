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

## 3. Kiểm chứng DEV (`http://127.0.0.1:8079`, `tp_tanphat_review`)

- **Triển khai DEV (`deploy-dev`):** nâng cấp sạch 7 module (`tp_organization 20.0.3.2.0`, `tp_hr_workspace 20.0.2.1.3`, `tp_web_login 20.0.2.6.0`, `tp_branding 20.0.2.16.0`, `tp_admin_delegation 20.0.3.3.6`, `tp_request 20.0.3.0.0`, `tp_personal_tools 20.0.3.3.1`), `database.is_neutralized=True`.
- **SQL & Tài nguyên DEV:**
  - `tp_cong_ty_con`: `CONG_NGHE|Công nghệ|10|t`, `TACICO|TACICO|20|t`, `XN22.12|XN22.12|30|t`.
  - `tp_loai_yeu_cau`: `AUTH_PASSWORD_RESET|Yêu cầu cấp lại mật khẩu|password_reset|t|users`.
  - `auth_signup.reset_password = True`; `/dang-nhap` `200` (`HAS_FORGOT_LINK=True`), `/quen-mat-khau` `200` (`HAS_CONTACT=True`, `HAS_NOTE=True`, `HAS_PWD_INPUT=False`); biên dịch `web.assets_web.min.css` & `.min.js` `200` (`0` lỗi `libsass`).
- **Odoo Unit & Security Regression Tests (8 suite trên `tp_tanphat_review`):** **56/56 PASS (`0 failed, 0 errors`, `TEST_RC=0`)**:
  - `TestSubsidiaryOrg` (2/2), `TestSubsidiaryWorkspace` (4/4)
  - `TestBrandingHttp` (18/18), `TestSecExtHarden001Branding` (6/6)
  - `TestNativeLogin` (9/9), `TestSecExtHarden001Login` (4/4)
  - `TestPasswordResetRequestFlow` (3/3), `TestTpRequestWorkflow` (10/10)
- **Kiểm thử Trình duyệt Playwright thực tế (`1440×900` PC & `390×844` Mobile, `0` `pageerror`, `0` `console.error`, `0px` tràn ngang):**
  1. **Sơ đồ tổ chức (`/app/nhan-su/so-do-quan-ly`) & Công ty thành viên (`/app/nhan-su/cong-ty-thanh-vien`):**
     - Thanh chuyển đơn vị đúng thứ tự `Tấn Phát → Công nghệ → TACICO → XN22.12 → Toàn hệ sinh thái`.
     - Khối `KHỐI CÔNG TY THÀNH VIÊN` không còn thẻ `<h2>` `"Các Công ty thành viên trực thuộc (...)"`; 3 khối công ty thành viên hiển thị đúng thứ tự **`Công nghệ` → `TACICO` → `XN22.12`**; tràn ngang `delta=0` trên cả `1440px` và `390px`.
  2. **Trang công khai `/dang-nhap` → `/quen-mat-khau`:**
     - Liên kết `Quên mật khẩu?` hiển thị sẵn trên `/dang-nhap`, điều hướng mượt sang `/quen-mat-khau`; `0` ô `input[type="password"]`; cỡ chữ ô nhập trên Mobile `390×844` đạt `16px/16px/16px`, `delta=0`.
     - **Zero Account Enumeration:** nội dung xác nhận cho tài khoản có thật và tài khoản không tồn tại giống hệt nhau 100%; gửi lặp lần 2 tự gộp chống spam (`Nhắc lại 1 lần`), `0` bản ghi `mail.mail`.
  3. **Admin hệ thống xử lý phiếu Request → Đặt lại mật khẩu & Hoàn tất → Nhân viên đăng nhập lại:**
     - Chuông Navbar & badge `Cần tôi duyệt` cập nhật tức thì; thẻ thông tin hiển thị đủ Họ tên, Mã TP, `login`, Đơn vị/Phòng ban, Chức vụ, Liên hệ xác nhận và Lý do.
     - Bấm `Đặt lại mật khẩu & Hoàn tất` → qua `@check_identity` → mở hộp thoại OWL `TpRequestPasswordResetDialog` (đã bổ sung biến CSS `--tp-req-*` trực tiếp trên `.tp_req_pwd_dialog` sau khi rà soát ảnh chụp nút footer modal); nhập mật khẩu yếu `123456` bị chặn bởi `InlineErrors` với `0` toast `danger`; nút `Tạo mật khẩu ngẫu nhiên an toàn` sinh mật khẩu 12 ký tự khớp ô xác nhận; hoàn tất đặt lại mật khẩu chuyển phiếu sang `Đã duyệt`, `0` lộ mật khẩu văn bản rõ trong DOM/DB.
     - Nhân viên đăng nhập lại bằng mật khẩu cũ bị từ chối, bằng mật khẩu mới vào `/app/trang-chu` thành công 100%.
  4. **Dọn dữ liệu QA trên DEV:** đã xóa sạch 2 tài khoản QA tạm, nhân sự `TP998`, phiếu test và lịch sử trên `tp_tanphat_review`.

---

## 4. Phát hành Production đợt 1 (`rel-20261229-002` — `b1a8a3e1c`) & Bổ sung `AUTH-RESET-REQUEST-002` (`CHG-20261229-007`)

- **Phát hành Production `rel-20261229-002` (`2026-12-29T05:19:02Z`, `USER-STANDING-20261208-TPD-AUTO`):**
  - Backup tự động: `C:\TANPHAT-backups\prod-env\20261229T121444` (`11,041,123` B, `dump_sha256=A65E85EE5E9AE740982807988F513A20AB3FEACFC52AF7CDC301A997179DFCFF`, `toc_lines=16,809`, `filestore_sha256=42EAF0A4F9FB92F4CEDB57A3891CE994EFF38F842F9C2101C33FBE735E4F4142`, `pause=20.38s`).
  - Image: `tanphat-one-prod:rel-20261229-002` (`sha256:e7feca862aaa...`).
  - Hậu kiểm công khai `https://tpdholding.vn`: `/web/health`, `/dang-nhap`, `/quen-mat-khau` `HTTP 200` (`ENV=production`, `REL=b1a8a3e1`), `PROD_ERR_COUNT=0`, `tp_cong_ty_con` đúng `CONG_NGHE(10) → TACICO(20) → XN22.12(30)`, `AUTH_PASSWORD_RESET` active, `PRE == POST` (`hr_dept=16`, `hr_emp=83`, `users=65`, `sub=3`, `req=58`, `req_type=25`, `partner=430`, `mail_mail=1144`).
- **Bổ sung theo chỉ thị trực tiếp (`AUTH-RESET-REQUEST-002` / `CHG-20261229-007`):**
  - Thêm ô **Mật khẩu mới mong muốn \*** + **Nhập lại mật khẩu mới \*** trên `/quen-mat-khau` (nút ẩn/hiện `.o_show_password`, mobile `16px`), validate thuần trên dữ liệu POST trước truy vấn DB (giữ 100% Zero Account Enumeration, không echo mật khẩu về HTML), băm PBKDF2-SHA512 một chiều ngay trong bộ nhớ (`pwd_reset_desired_hash`), tuyệt đối `0` lưu văn bản rõ, không cho reminder ẩn danh ghi đè hash, tự xóa hash khi duyệt hoặc từ chối.
  - Bổ sung nút duyệt 1 chạm **`Duyệt & Đổi mật khẩu`** (`action_approve_desired_password_reset` + `@check_identity` + `_set_encrypted_password` + `_tp_invalidate_user_sessions` + `tp.hr.employee.audit`) chỉ dành cho **Admin tối cao** và **Admin hệ thống** (`DEC-062`/`DEC-076`); giữ nút phụ `Đặt mật khẩu khác...` và `Từ chối yêu cầu`.
  - **Kiểm chứng DEV (`00a535b71`):**
    - 5 suite Odoo unit/security tests: **41/41 PASS (`0 failed, 0 errors`, `TEST_RC=0`)** (`TestNativeLogin`, `TestSecExtHarden001Login`, `TestBrandingHttp`, `TestSecExtHarden001Branding`, `TestPasswordResetRequestFlow` 4/4 gồm `test_04_http_one_click_approve_desired_password_via_check_identity`).
    - Playwright thực tế (`1440×900` PC & `390×844` Mobile): **PASS 100%** (`0` `pageerror`, `0` `console.error`, `0px` tràn ngang, 5/5 ô mobile `16px`, Zero Enumeration 100% đồng nhất, nút modal `#059669`, 1-click `Duyệt & Đổi mật khẩu` đổi đúng sang mật khẩu người dùng nhập, đăng nhập mật khẩu cũ thất bại và mật khẩu mới vào `/app/trang-chu` thành công, `0` rò rỉ mật khẩu văn bản rõ). Đã dọn sạch dữ liệu QA tạm trên `tp_tanphat_review` (`DEV_QA_CLEANED_OK`).
  - **Phát hành Production `rel-20261229-003` (`00a535b71dca6340bbe70468f5cc604a6f45be73`, `2026-12-29T05:46:35Z`, `USER-STANDING-20261208-TPD-AUTO`):**
    - Backup tự động: `C:\TANPHAT-backups\prod-env\20261229T124127` (`11,036,682` B, `dump_sha256=B9F4F86268515BEB4DBB7E71F1730918ED6807096DD95D72E5242BD02E6CE924`, `toc_lines=16,817`, `filestore_sha256=A97929AA18C86709E11A471CE316E1891E140085EB072EEA94C6129FC1C95F88`, `pause=17.63s`).
    - Image: `tanphat-one-prod:rel-20261229-003` (`sha256:2f0086c1f357...`). Rollback: `rel-20261229-002`.
    - Hậu kiểm công khai `https://tpdholding.vn`: `/web/health`, `/dang-nhap` (`LOGIN_FORGOT=True`), `/quen-mat-khau` (`DESIRED_PW=True`, `DESIRED_CONFIRM=True`, `NO_DEV=True`) đều `HTTP 200` (`ENV=production`, `REL=00a535b7`); `tp_web_login.assets_login.min.css` (`24,061` B, `HAS_DESIRED_CSS=True`), `web.assets_web.min.css` (`/web/assets/1ed03b5/web.assets_web.min.css`, `2,457,743` B, `modal_btn=True`, `desired_badge=True`, `no_err=True`), `web.assets_web.min.js` (`/web/assets/679ef9b/web.assets_web.min.js`, `11,356,554` B, `approved_act=True`, `dialog_act=True`, `no_old_org_h2=True`) đều `200`; `PROD_ERR_COUNT=0`; SQL `PRE == POST` (`hr_dept=16`, `hr_emp=83`, `users=65`, `sub=3`, `req=58`, `req_type=25`, `partner=430`, `mail_mail=1144`), `tp_cong_ty_con` đúng `CONG_NGHE(10) → TACICO(20) → XN22.12(30)`, cột `pwd_reset_desired_hash` sẵn sàng, đủ 7 phiên bản module; `vmms=Running` (`Get-VM admin` không có), `tp-9router=running (restarts=0)`, laptop `9router` `307`, `C:` trống `21.13 GB`.
