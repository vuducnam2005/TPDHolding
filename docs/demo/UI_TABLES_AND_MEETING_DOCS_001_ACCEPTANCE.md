# Biên Bản Nghiệm Thu: Chuẩn Hóa Tự Động Căn Chỉnh Bảng Đa Khung Hình & Đính Kèm Tài Liệu Cuộc Họp 2 Giai Đoạn (`UI-TABLES-AUTO-FIT-AND-MEETING-DOCS-001`)

- **Mã thay đổi:** `CHG-20261228-001` (biên nhận phát hành: cập nhật ngay sau khi hoàn tất `deploy-dev` & `release-prod`).
- **Phạm vi addon & phiên bản:**
  - `tp_personal_tools 20.0.3.2.0`
  - `tp_web_home 20.0.5.4.2`
  - `tp_hr_workspace 20.0.1.36.4`
  - `tp_hr_attendance 20.0.6.0.12`
  - `tp_request 20.0.2.9.8`
  - `tp_digital_office 20.0.2.4.5`
  - `tp_equipment 20.0.2.0.3`
  - `tp_partner 20.0.3.1.3`
  - `tp_web_login 20.0.2.5.5`
- **Ủy quyền phát hành Production:** `USER-STANDING-20261208-TPD-AUTO` (`https://tpdholding.vn`).

---

## 1. Nhiệm vụ A — Tổng Rà Soát & Chuẩn Hóa Tự Động Căn Chỉnh Toàn Bộ Bảng (Adaptive Auto-Fit Engine)

### Nguyên nhân gốc rễ đã khắc phục triệt để
1. **`overflow-wrap: anywhere` / `word-break: break-all` trên ô bảng (`th, td`):** Khi khung hình thu hẹp (`1280px–1366px` có mở sidebar trái) hoặc 1 cột chứa văn bản dài (ví dụ 8 phòng ban tham dự), trình duyệt ép co các cột bên cạnh khiến từ tiếng Việt và badge bị xé giữa âm tiết (`"Đan / ▶ g / họp"`, `"Trong / công / ty"`).
2. **Thiếu `<colgroup>` & `min-width` bảo vệ:** Bảng 10 cột `Lịch công tác tuần` và các bảng OWL không khóa tỷ trọng theo vai trò cột, không tách `white-space: nowrap` cho badge/trạng thái/khung giờ/nút hành động.
3. **Ô Tìm nhanh hẹp & thanh công cụ chiếm chiều cao:** `input` tìm kiếm bị cắt cụt chữ placeholder (`"địa điể"`), thiếu khoảng đệm đáy `84–88px` để tránh nút tròn nổi `AI` che dòng cuối.

### Bảng tổng hợp các phân hệ đã chuẩn hóa
| Phân hệ / Module | Bảng / Màn hình | Tệp SCSS / XML đã cập nhật | Chuẩn hóa đã áp dụng | Playwright 7+ khung hình |
|---|---|---|---|---|
| **Đặt lịch họp và công tác** (`tp_personal_tools 20.0.3.2.0`) | Lịch công tác tuần (`.is-official`), Công tác ngoài công ty (`.is-external`), Biểu đồ điều hành, Lịch của tôi (`schedule_mine`), Cài đặt phòng họp | `schedule/schedule.scss`, `schedule_views.xml`, `schedule_shared.xml`, `schedule_mine.scss`, `schedule_settings.scss`, `room_booking.scss` | Tái thiết kế giao diện thoáng đẹp; gỡ `overflow-wrap: anywhere` trên `th, td`; khóa `white-space: nowrap` cho toàn bộ badge/thời gian/thứ/buổi/nút; `<colgroup>` 10 cột chuẩn + căn top-baseline đồng bộ; `ScheduleAttendanceCell` hiển thị chip gọn + `+N đơn vị`; ô Tìm nhanh rộng `>= 225px` (`321–1184px` đo thực tế); đệm đáy `88px` tránh nút AI | **PASS** `1920`, `1536`, `1440`, `1366`, `1280`, `1024`, `768`, `390`, `360` (`0` broken badges, `0` broken times, `0` overlap, `0px` doc overflow) |
| **Việc cá nhân & Lịch làm việc** (`tp_personal_tools 20.0.3.2.0`) | Chế độ Danh sách Việc cá nhân, Agenda Lịch làm việc | `todo/todo_workspace.scss`, `calendar/personal_calendar_view.scss` | Gỡ ngắt chữ giữa từ, khóa badge/nút 1 dòng, đệm đáy tránh nút AI | **PASS** `1366`, `1280`, `390` |
| **Khung Bảng Native Odoo & Thẻ Mobile** (`tp_web_home 20.0.5.4.2`) | Toàn bộ `.o_list_table` hệ thống (Nhân viên, Phòng ban, Chức vụ, Ngân hàng, Sổ phân quyền Admin, Thiết bị, CRM...) | `views/tpd_native_ui.scss`, `mobile/mobile_table_cards.scss` | Khóa `.badge` / `.o_badge` 1 dòng `inline-flex`, `word-break: normal`, khoảng trống icon sort ở `thead th`, đệm đáy danh sách, gỡ `overflow-wrap: anywhere` trên mobile cards | **PASS** `1920`, `1536`, `1440`, `1366`, `1280`, `768`, `390` |
| **Nhân sự (TP HR)** (`tp_hr_workspace 20.0.1.36.4`) | Danh sách nhân viên, Hồ sơ cần bổ sung, Lưu trữ, Nhật ký hồ sơ | `table/table.scss` | Khóa pill tình trạng/loại hình lao động 1 dòng, bảo toàn căn giữa avatar & `0px` tràn ngang | **PASS** `1920` → `390` (7/7 khung hình) |
| **Chấm công** (`tp_hr_attendance 20.0.6.0.12`) | Tổng quan chấm công, Công của tôi, Bảng chấm công Ngày/Tuần/Tháng | `board/board.scss`, `attendance.scss`, `dashboard.scss` | `box-sizing: border-box` khớp pixel cột sticky, `white-space: nowrap` giờ/ngày/Vào-Ra, `min-width` desktop reset về `0` trên mobile card, đệm đáy `84px` | **PASS** `1920` → `390` (7/7 khung hình) |
| **Đề xuất & Phê duyệt + Yêu cầu chấm công** (`tp_request 20.0.2.9.8`) | Danh sách Đề nghị, Trung tâm Yêu cầu chấm công 8 loại đơn, Bảng đối chiếu phiên bản `.tp_req_diff_table`, 7 tab Quản trị | `attendance_requests/attendance_requests.scss`, `styles/request.scss` | Gỡ `overflow-wrap: anywhere` / `word-break: break-all`; khóa mã phiếu, loại đơn, badge trạng thái 1 dòng; bảng có `min-width` desktop & cuộn ngang mượt khi mở sidebar, chuyển thẻ dọc `<= 767.98px` | **PASS** `1920` → `390` (14/14 kiểm tra trên 2 màn) |
| **Thông báo nội bộ** (`tp_digital_office 20.0.2.4.5`) | Thông báo nhận, Đã tạo, Toàn bộ, Quyền phát, Nhật ký, Người tiếp nhận | `announcement_workspace.scss` | Gỡ `overflow-wrap: anywhere`; khóa badge trạng thái/mức độ/phạm vi 1 dòng; `min-width: 820px` trên desktop reset `0` trên mobile | **PASS** `1920` → `390` (7/7 khung hình) |
| **Kho thiết bị & CRM** (`tp_equipment 20.0.2.0.3`, `tp_partner 20.0.3.1.3`) | Danh sách Thiết bị, Bàn giao/Thu hồi, Sửa chữa, Kiểm kê, Danh bạ CRM | `tp_equipment/table/table.scss`, `workspace/workspace.scss`, `tp_partner/list/table.scss` | Gỡ `overflow-wrap: anywhere` trên badge & ô wrap; khóa 1 dòng badge trạng thái; đệm đáy `84px` | **PASS** `1920` → `390` (7/7 khung hình) |
| **Tài khoản & Bảo mật** (`tp_web_login 20.0.2.5.5`) | Bảng Phiên đăng nhập & Lịch sử phiên, Passkey | `security/account_security.scss` | `min-width: 600px` cho bảng phiên trong container cuộn ngang, khóa chip trạng thái 1 dòng, đệm đáy `84px` | **PASS** `1366`, `1280`, `390` |

---

## 2. Nhiệm vụ B — Đính Kèm Tài Liệu Cuộc Họp 2 Giai Đoạn (`pre_meeting` & `post_meeting`)

### Kiến trúc dữ liệu & bảo mật (`custom_addons/tp_personal_tools/models/schedule_attachments.py`)
- Mở rộng `ir.attachment` thêm trường `tp_meeting_doc_stage` (`pre_meeting` / `post_meeting`, `index=True`). Mọi tệp đính kèm lịch cũ không có `tp_meeting_doc_stage` mặc định hiểu là `pre_meeting` (tương thích ngược 100%).
- **Lưu nguyên tử khi tạo mới (`_PENDING_ATTS` sentinel):** Hỗ trợ chọn/kéo-thả nhiều tệp ngay từ lúc mở Form **Tạo lịch mới** (trước khi `calendar.event` có ID) cho cả lịch *Trong công ty* (vẫn giữ khóa phòng `FOR UPDATE`) lẫn *Ngoài công ty*.
- **Cập nhật tức thì sau cuộc họp trên Chi tiết lịch (`ScheduleDetail`):** Cung cấp 2 RPC riêng `tp_schedule_upload_attachments(event_id, stage, files)` và `tp_schedule_delete_attachment(event_id, attachment_id)` cho phép Chủ trì / Người tạo / Admin tải lên biên bản họp, kết luận, báo cáo, ảnh nghiệm thu chỉ bằng 1 cú nhấp chuột mà không cần mở lại form sửa.
- **Bảo mật tuyệt đối:**
  - `public = False`, `access_token = False`, gắn đúng `res_model = 'calendar.event'`, `res_id = event.id`.
  - Chặn tệp thực thi/script nguy hiểm ở cả client lẫn backend (`.exe`, `.dll`, `.bat`, `.cmd`, `.ps1`, `.vbs`, `.js`, `.msi`, `.scr`, `.hta`, `.com`, `.svg`, `.html`, …), giới hạn `25 MB/tệp` (`MAX_EVENT_ATTACHMENT_BYTES`), tối đa `20` tệp/lượt.
  - Quyền tải lên/xóa: chỉ Người tạo (`user_id`/`create_uid`), Người chủ trì/Trưởng đoàn (`tp_host_employee_id.user_id`), hoặc Admin có quyền sửa lịch (`_tp_can_modify_event()`), và bị khóa khi lịch đã hủy.
  - Bảo vệ lịch riêng tư (`private`): người ngoài nhận `pre_attachments = []`, `post_attachments = []`, `attachment_count = 0`; đồng thời `IrAttachmentCalendarPrivacy` & `IrBinaryCalendarPrivacy` chặn truy cập ORM và `/web/content/<id>`.
- **Thông báo nội bộ & đồng bộ (`0` email ngoài):**
  - Tạo lịch có tệp chuẩn bị: thông báo chuông nội bộ kèm dòng `"📎 Đính kèm N tài liệu chuẩn bị cuộc họp"`.
  - Tải lên tài liệu sau cuộc họp (`post_meeting`): tự động bắn thông báo chuông + `bus_service` tới thành viên tham dự (trừ người vừa tải lên): `"📄 Đã cập nhật tài liệu sau cuộc họp / công tác “<Tiêu đề>”: <Tên tệp…>"`; `mail.mail == 0`.
  - Đồng bộ hiển thị huy hiệu `📎 N tệp` / `📄 Có tài liệu sau họp` trên Dashboard, Bảng Lịch công tác tuần, Lịch ngoài công ty, Lịch của tôi, file xuất Excel (`.xlsx`), và danh sách tải tệp trực tiếp cả 2 giai đoạn trong **Việc cá nhân (`TodoDetailDrawer`)**.
- **An toàn OWL 3 & `libsass`:** Toàn bộ thao tác đọc/upload/xóa async dùng `useScope` + `onWillDestroy` (`ASYNC-LIFECYCLE-001`), mọi lỗi validation/upload hiển thị qua `InlineErrors` + `saveError` (`0` toast `danger`), biểu thức CSS hỗn hợp bọc `unquote("min(...)")`.

---

## 3. Kết Quả Kiểm Thử Tự Động & Nghiệm Thu Trực Quan

1. **Static, AST & Biên dịch Sass:**
   - `git diff --check`: `rc = 0`.
   - `py_compile` & `ruff check --select E9,F,B`: **`0` lỗi** trên toàn bộ tệp Python.
   - `xml.etree.ElementTree.parse`: **`7/7` XML OK**.
   - `node --check`: **`6/6` JS OK**.
   - `libsass` compile thực tế: **`19/19` SCSS OK (`0` lỗi)**.
2. **Odoo Backend Tests (`tp_tanphat_test`):**
   - `TestScheduleAttachments` (4 test mới: tạo mới đính kèm 2 tệp `pre_meeting` + `0` email, upload 2 tệp `post_meeting` + thông báo nội bộ + đồng bộ Việc cá nhân + quyền xóa, tương thích ngược tệp cũ, chặn `.exe/.bat/.ps1/.js/.svg/.html` + quá 25 MB + attendee trái quyền + IDOR lịch `private` + lịch đã hủy) + `TestRoomBooking` + `TestMeetingParticipantsAndEmail` + `TestRoomSettings` + `TestSecQa001PersonalToolsSecurity`:
   - Kết quả: **`32/32 tests` (`42` sub-tests) PASS — `0 failed, 0 errors`**.
3. **Playwright Multi-Viewport Geometry & 2-Stage Attachment E2E (12 màn hình × 7+ khung hình):**
   - Kịch bản E2E thực tế: chặn tệp `.exe` bằng `InlineErrors` (`0` toast `danger`) → đính kèm 2 tệp `pre_meeting` khi tạo lịch mới → mở `ScheduleDetail` xác nhận 2 thẻ tệp chuẩn bị → upload 2 tệp `post_meeting` trực tiếp trong `ScheduleDetail` → tải xuống `/web/content/<id>?download=true` đạt **HTTP `200`** khớp nội dung → xác nhận chip tài liệu sau họp trên bảng Lịch công tác tuần → mở **Việc cá nhân (`TodoDetailDrawer`)** xác nhận đủ `4` tệp (2 chuẩn bị + 2 sau họp).
   - Quét hình học DOM tự động: **`73/73` lượt kiểm tra PASS** across `1920×1080`, `1536×864`, `1440×900`, `1366×768`, `1280×800`, `1024×768`, `768×1024`, `390×844`, `360×800`:
     - `docOverflow = 0` trên `73/73` lượt.
     - `brokenBadges = 0`, `brokenTimes = 0`, `cellOverlaps = 0`, `toolbarClipped = false` trên `73/73` lượt.
     - `pageErrors = 0`, `consoleErrors = 0`, `httpErrors = 0`.
   - Đã mở và nghiệm thu trực quan bằng mắt toàn bộ ảnh chụp PNG tại `1920×1080`, `1440×900`, `1366×768`, `1280×800`, `768×1024`, `390×844`, `360×800` (ảnh lưu tạm tại `.local/tables-and-meeting-docs-001/shots/`, không đưa vào Git) và dọn sạch hoàn toàn dữ liệu QA tạm trên `tp_tanphat_test`.

---

## 4. Biên Nhận Phát Hành DEV (`127.0.0.1:8079`) & PRODUCTION (`https://tpdholding.vn`)

*(Đang cập nhật ngay sau khi hoàn tất bước `deploy-dev` và `release-prod`.)*
