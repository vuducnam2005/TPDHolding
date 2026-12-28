# Biên bản nghiệm thu — `GOOGLE-CALENDAR-AUTO-SYNC-001` (`CHG-20261228-010`)

- **Mã nhiệm vụ:** `GOOGLE-CALENDAR-AUTO-SYNC-001`
- **Phạm vi mã nguồn:** `tp_hr_workspace 20.0.2.1.1`, `tp_personal_tools 20.0.3.3.0`, `scripts/tp_dev_refresh.py`
- **Căn cứ phát hành Production:** `USER-STANDING-20261208-TPD-AUTO`

## 1. Cấu hình Google Cloud OAuth2 (Miễn phí 0đ — Free Tier)

- **Project Google Cloud:** `TPD-Holding-Calendar` (`tpd-holding-calendar`) — không kích hoạt billing / gói trả phí.
- **API kích hoạt:** `Google Calendar API` (`calendar-json.googleapis.com`).
- **Tài khoản Gmail đại diện Công ty:** `vuducnamff2005@gmail.com`.
- **OAuth Consent Screen (Google Auth Platform):** App name `TPD Holding`, Audience `External`, Publishing status **`In production`** (giữ `refresh_token` bền vững lâu dài, không bị hết hạn sau 7 ngày), domain `https://tpdholding.vn`.
- **OAuth 2.0 Client:** Desktop app `TPD Holding Calendar Sync`, scope tối thiểu duy nhất `https://www.googleapis.com/auth/calendar.events` (đã xác thực lấy `refresh_token` và gọi kiểm tra `calendar_verified=True`).
- **Bảo mật khóa:** lưu ngoài Git tại `C:\TANPHAT-prod\secrets\google_calendar_oauth.json` trên `PAC-PC` (ACL đồng bộ theo `ai_secrets.json`: chỉ `PAC-PC\Admin`, `BUILTIN\Administrators`, `NT AUTHORITY\SYSTEM`), mount chỉ đọc (`:ro`) vào `tp-prod-odoo` tại `/run/tp-secrets/google_calendar_oauth.json`; tuyệt đối không lưu vào Git, DB config parameter hay log.

## 2. Kiến trúc & Bảo mật đã triển khai

1. **Zero-Action cho nhân viên (`tp_hr_workspace/models/my_profile.py`, `static/src/my_profile/*`):**
   - Nhân viên chỉ cần điền/cập nhật `private_email` hoặc `work_email` trong *Hồ sơ của tôi* (`/app/nhan-su/ho-so-cua-toi`), không cần OAuth/QR/cài đặt thêm.
   - `_tp_resolve_employee_calendar_email(emp)` kiểm tra định dạng chuẩn, chặn domain nội bộ/giả (`.local`, `.internal`, `.invalid`, `example.com`), ưu tiên `@gmail.com` và chỉ lấy nhân sự `active=True` có tài khoản nội bộ không bị khóa (`user.active == True and not user.share`).
   - Không phơi `private_email` qua bất kỳ API danh bạ hay bộ chọn người tham dự nào.
   - Hiển thị chú thích kết nối tự động ngay dưới trường *Email cá nhân* trong *Hồ sơ của tôi*.

2. **Hàng đợi bất đồng bộ `tp.google.calendar.outbox` (`tp_personal_tools/models/google_calendar_sync.py`):**
   - Bảng DB `tp_hang_doi_google_calendar`, ACL chỉ `base.group_system` và `tp_admin_delegation.group_original_admin`.
   - Gộp chống trùng theo `event_id`; kích hoạt luồng nền nhẹ sau `cr.postcommit` (không gọi HTTP trong transaction CRUD, không chặn UI lưu lịch) + `ir.cron` mỗi 2 phút tự retry exponential backoff tối đa 5 lần và dọn bản ghi `done` > 30 ngày.
   - Khóa cứng 3 cờ bảo mật trên mọi payload Google API v3:
     - `guestsCanModify = False`
     - `guestsCanInviteOthers = False`
     - `guestsCanSeeOtherGuests = False` (nhân viên không thấy địa chỉ `@gmail.com` cá nhân của đồng nghiệp/Lãnh đạo)
   - Múi giờ `Asia/Ho_Chi_Minh`, chuông nhắc popup `30` phút và `10` phút; lịch `private` gắn `visibility="private"` và không rò rỉ thông tin cho người ngoài.
   - Tự đồng bộ bù lịch đang/sắp diễn ra khi nhân viên điền hoặc đổi email, và tự gỡ email khỏi các lịch tương lai khi khóa tài khoản (`res.users.active=False`) hoặc lưu trữ nhân sự (`hr.employee.active=False`).
   - Giữ nguyên `0` email SMTP nội bộ Odoo (`tp_in_app_meeting = True`).

3. **Khóa cứng DEV/Test (`DEC-077`) & Giao diện quản trị:**
   - `_is_gcal_neutralized(env)` trả về `True` bắt buộc khi `database.is_neutralized=True`, `tp_personal_tools.gcal_neutralized=True` hoặc `TP_ENV_MODE != 'production'`.
   - `scripts/tp_dev_refresh.py` bổ sung khóa `tp_personal_tools.gcal_neutralized=True`, xóa mọi tham số Google token nếu có, xóa bảng `tp_hang_doi_google_calendar` và đặt lại `calendar_event.tp_gcal_*` khi làm mới DEV.
   - Bổ sung thẻ **Kết nối Google Calendar Tự động** + nút *Kiểm tra kết nối & Đẩy lại hàng đợi lỗi* tại *Đặt lịch họp và công tác › Cài đặt* (chỉ Admin tối cao & Admin hệ thống) và dòng trạng thái không lộ email trong *Chi tiết lịch (`ScheduleDetail`)*.

## 3. Kiểm tra tĩnh & Tự động

- **Kiểm tra tĩnh:** `py_compile` (`10/10`), `ruff --select E9,F,B` (`0` lỗi trên `9/9` file addon), XML (`4/4`), `node --check` (`2/2`), `libsass` (`3/3`), `git diff --check` đạt.
- **Odoo backend tests trên bản sao 1:1 Production tại DEV (`tp_tanphat_review`, SHA `4e5a99dc0`):** **`34/34 PASS` (`0 failed, 0 errors`, `ODOO_TEST_EXIT=0`)**:
  - `TestGoogleCalendarSync`: **6/6 PASS** (`test_01` phân giải email & cách ly PII `private_email`, `test_02` payload nội bộ/ngoài công ty + 3 cờ bảo mật `guestsCanModify/InviteOthers/SeeOtherGuests=False` + múi giờ `Asia/Ho_Chi_Minh` + `0` `mail.mail`, `test_03` gộp sửa → `PATCH` + hủy/xóa → `DELETE`, `test_04` nhân viên tự điền/đổi email trên *Hồ sơ của tôi* & khóa tài khoản tự đồng bộ bù/gỡ, `test_05` lịch `private` + khóa cứng `database.is_neutralized=True` / `TP_ENV_MODE!=production` = `0` HTTP call, `test_06` chặn non-admin & retry backoff + che token `[REDACTED]`).
  - Hồi quy `tp_personal_tools`: `TestMeetingParticipantsAndEmail` (**3/3 PASS**), `TestRoomSettings` (**6/6 PASS**), `TestScheduleAttachments` (**4/4 PASS**), `TestScheduleGov` (**15/15 PASS**).
- **Bundle DEV (`127.0.0.1:8079`):** `database.is_neutralized=True`, bảng `tp_hang_doi_google_calendar` sẵn sàng, `/dang-nhap` `200`, `DEV_CSS` (`200`, `2,450,477` B, `hasGcalCard=True`, `hasProfileHint=True`), `DEV_JS` (`200`, `11,331,000` B, `hasTestRetry=True`, `hasGcalHint=True`).

## 4. Biên nhận DEV & Production (`CHG-20261228-015`)

- **DEV (`http://127.0.0.1:8079`, `tp_tanphat_review`, SHA `4e5a99dc077c2aa26909765935b0610bd70d3e2d`):** `deploy-dev` `exit=0`, `tp_hr_workspace 20.0.2.1.1`, `tp_personal_tools 20.0.3.3.0`, `database.is_neutralized=True`, `34/34` Odoo backend tests PASS (`0 failed, 0 errors`), bundle CSS/JS `HTTP 200` đủ marker.
- **Production (`https://tpdholding.vn`, tag `rel-20261228-004`, SHA `5e8b3054ae6101e0eee07876351ab94db37a3771`, ủy quyền `USER-STANDING-20261208-TPD-AUTO`):**
  - **Backup trước nâng cấp (`2026-12-28T09:07:19.9243862Z`, `pause=15.75s`):** `C:\TANPHAT-backups\prod-env\20261228T160701`
    - `dump_bytes`: `11,004,337` · `toc_lines`: `16,775`
    - `dump_sha256`: `9854121DC7201119B90E990958D28158C684B69650A3F07E35BD546C2A1F853D`
    - `filestore_sha256`: `CEBD142C4F38C07B87B271F13863C35779CCC0AE3111D6493242CB3E937E625C`
  - **Image bất biến & cấu hình secret:** `tanphat-one-prod:rel-20261228-004` (`4f63b6ec2ba5`, `running`, `restarts=0`); `C:\TANPHAT-prod\secrets\google_calendar_oauth.json` mount `:ro` vào `/run/tp-secrets/google_calendar_oauth.json` trên riêng `tp-prod-odoo`.
  - **Hậu kiểm công khai:** `verify_public_urls.py` **`100% PASS`**, `/web/health` `200` (`production`, `5e8b3054`), `/dang-nhap` `200` (`0` lỗi console/page/HTTP trên trình duyệt Antigravity), CSS `/web/assets/1704780/web.assets_web.min.css` (`200`, `2,449,401` B, `gcalCard=True`, `profHint=True`), JS `/web/assets/cd423e8/web.assets_web.min.js` (`200`, `11,315,381` B, `testRetry=True`, `gcalHint=True`), `ir_cron_tp_google_calendar_outbox` `active=true`, `PROD_LOG_ERRORS=0`.
  - **Nghiệm thu sống Google Calendar API v3 (tài khoản đại diện `vuducnamff2005@gmail.com`, không gửi tới nhân sự thật):**
    - Kiểm tra kết nối: `GCAL_LIVE_OK=True`, trạng thái **`Đang hoạt động`**.
    - Tạo lịch: lưu UI `43.7 ms`, đồng bộ Google Calendar `1.51 s` (`gid=nqjo61g80oibgb5nnsbuo4ntp0`, xác minh trực tiếp qua Google API `GET`: `guestsCanSeeOtherGuests=False`, `guestsCanInviteOthers=False`, `Asia/Ho_Chi_Minh`, `reminders: popup 30p & 10p`).
    - Cập nhật lịch (`PATCH`): `1.61 s` (Google trả về tiêu đề mới chính xác).
    - Hủy lịch (`DELETE`): `1.56 s` (`google_status=cancelled`, `odoo_gid_cleared=True`), `0` email SMTP nội bộ Odoo, đã dọn sạch dữ liệu kiểm thử.
  - **Đối soát SQL `PRE == POST`:** `hr_department=15`, `hr_employee_active=83`, `res_users_active=45`, `tp_yeu_cau=58`, `tp_cham_cong_ngay=2076`, `calendar_event_active=5`, `mail_mail=1144`, `maintenance_equipment=57`, `res_partner=430`, `gcal_outbox=0`.
  - **Hạ tầng bảo vệ (kiểm tra chỉ đọc trước/sau):** `tp-9router` & `tp-device-gateway` nguyên vẹn (`StartedAt=2026-12-21T02:10:28Z`, `restarts=0`), laptop `9router` (`localhost:20128`) `HTTP 307`, `vmms=Running` (`Get-VM -Name admin`: không tồn tại VM `admin` ở cả trước/sau), ổ `C:` `7.25 GB → 6.55 GB`, `D:` `27.49 GB`.
  - **Rollback (nếu cần):** `scripts/tp_env_ctl.ps1 rollback -Target prod -Mode app -ToRelease rel-20261228-003`.
