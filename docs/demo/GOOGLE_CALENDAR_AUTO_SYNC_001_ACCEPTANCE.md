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

## 4. Biên nhận DEV & Production

- *Sẽ cập nhật đầy đủ SHA, backup SHA-256, đối soát SQL `PRE == POST`, kiểm công khai, nghiệm thu trình duyệt live và trạng thái hạ tầng bảo vệ ngay khi hoàn tất bước phát hành.*
