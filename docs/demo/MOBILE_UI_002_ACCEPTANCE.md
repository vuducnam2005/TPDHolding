# MOBILE-UI-002 — Tối ưu toàn bộ giao diện điện thoại

- **Change:** `CHG-20261224-005`. Nhánh `claude/mobile-ui-002`, cắt từ `origin/dev = origin/main = 53d27d07e`.
- **Phạm vi:** chỉ lớp hiển thị (SCSS/CSS, OWL, QWeb) của 11 module `tp_*`. Không đổi model, schema, quyền, URL, API, công thức hay workflow; không sửa `odoo/`, `addons/`, `frontend/`; không thêm thư viện.
- **PC (`>= 1024px`):** không đổi, bằng chứng ở mục 4.

## 1. Cách làm

| Lớp | Nơi đặt | Nội dung |
| --- | --- | --- |
| Nền dùng chung | `tp_web_home/static/src/mobile/mobile_foundation.scss` | Ô nhập 16px, vùng chạm 44/40px, navbar, drawer, thanh lọc, form native, hộp thoại dạng bottom sheet, máy ngang |
| Nút `Bộ lọc` | `mobile/mobile_filter_toggle.{js,xml}` | `MobileFilterToggle`: gập thanh lọc, hiện số tiêu chí đang dùng; chỉ vẽ khi `ui.isSmall` |
| Bảng rộng → thẻ | `mobile/mobile_table_cards.{js,scss}` | Service chép tiêu đề cột sang `data-label` khi màn hình nhỏ; từ 768px trở lên tắt và gỡ mọi dấu |
| Riêng từng module | `static/src/mobile.scss` của 9 module, `css/login.css` | Phần không dùng chung được |

Điều kiện `@media` dùng: `767.98px`, `575.98px`, `389.98px`, `339.98px`, `max-height: 480px` + ngang, và `pointer: coarse` giới hạn dưới 1024px.

## 2. Mười vùng màn hình

| # | Vùng | Thay đổi chính |
| --- | --- | --- |
| 1 | Trang chủ, bộ chọn ứng dụng, trang nhóm | KPI 2×2 số đỏ, ô ứng dụng 2 cột, bộ chọn toàn màn hình không bị thanh DEV che |
| 2 | Đăng nhập | Cả form và passkey nằm trong màn hình đầu ở 360, 390 và 844×390 |
| 3 | Nhân sự, tổ chức, hồ sơ | Danh sách thành thẻ có nhãn; chi tiết sơ đồ tổ chức là bottom sheet, đóng bằng nút, nền hoặc Escape |
| 4 | Chấm công | Bảng ngang chỉ ghim cột tên 124px kèm mã; ô ma trận 44px; nút yêu cầu 44px |
| 5 | Đề xuất và phê duyệt | Thanh Phê duyệt / Chuyển tiếp / Trả lại / Từ chối cố định ở đáy (cả máy ngang); chân form một hàng |
| 6 | Văn phòng số | Danh sách và soạn thông báo; biên bản họp dạng thẻ; chuông vừa màn hình |
| 7 | Việc cá nhân, lịch, phòng họp, trao đổi | Menu chuyển giai đoạn một chạm; drawer toàn màn hình; lịch Ngày/Tuần/Tháng hiện đúng |
| 8 | Kho thiết bị | Gập bộ lọc, thẻ, quét mã một cột; cuộn được trên máy ngang và tablet |
| 9 | AI, điều hành, quản trị doanh nghiệp | Nút AI 48px tránh thanh cố định; khung chat toàn màn hình, theo bàn phím ảo |
| 10 | CRM, hợp đồng, dự án, báo cáo | Dùng lớp nền chung và thẻ; dashboard CRM có nút `Bộ lọc` |

`tp_kd_workspace` không còn trên `origin/dev` nên không áp dụng.

### Lỗi có sẵn được sửa trong đợt này

- Lịch Ngày/Tuần/Tháng cao 0px (trắng) trên thiết bị cảm ứng, do `o_actionswiper` của Odoo không truyền chiều cao.
- Menu thao tác việc cá nhân mở dưới đáy màn hình trên điện thoại.
- Tổng quan kho, cấp phát, yêu cầu sửa chữa không cuộn được trên máy ngang.
- Ô nhập của form đối tác bị ép 14px (iOS tự phóng to khi chạm).
- Ô lọc `Đơn vị` ở Tổng quan nhân sự bị bóp gần hết chiều rộng trên máy ngang.

## 3. Khảo sát trước → sau

109 màn hình chính, Chromium giả lập cảm ứng, DB `tp_tanphat_test`, 3 vai trò (Admin, HR, nhân viên).

| Chỉ số | Trước | Sau |
| --- | --- | --- |
| Trang tràn ngang | 0 | 0 |
| Màn có ô nhập < 16px, điện thoại dọc (Admin) | 21/109 | 0/109 |
| Màn có ô nhập < 16px, 844×390 | 88/109 | 0/109 |
| Màn có ô nhập < 16px, 768×1024 | 84/109 | 0/109 |
| Màn khóa cuộn, 844×390 / 768×1024 | 3 / 1 | 0 / 0 |
| Màn còn nút < 40px, điện thoại dọc | 109/109 | 5/109 |
| Màn còn nút < 40px, 844×390 / 768×1024 | 109 / 109 | 33 / 34 |
| Hộp thoại lỗi | 0 | 0 |

Trên điện thoại dọc, phần còn lại gồm ô màu 20px của Odoo, ô tick việc 20px (vùng chạm thực 46px), nút phân đoạn biểu đồ 32px và liên kết trong dòng chữ. Trên máy ngang và tablet, còn các nút phụ của bố cục PC thu gọn như tên phòng ban ở sơ đồ tổ chức (18px), thanh biểu đồ CRM (34px), ô trạng thái kho (30px).

81 đường dẫn phụ đo thêm ở 390px (tài khoản Admin): 0 tràn ngang, 0 khóa cuộn; ô nhập 14px duy nhất tìm thấy (form đối tác) đã sửa.

Các dòng "bị cắt" còn lại là báo nhầm: khối `Tùy chọn bảng` đang đóng, ngăn lịch đang thu, dải tiêu đề cuộn ngang trong khung, tiêu đề ẩn cho trình đọc màn hình.

### Luồng chạm

Chạy bằng thao tác chạm: bộ chọn ứng dụng, 5 ngăn menu, bộ lọc, bảng công cuộn tới cuối, Công của tôi, 8 loại đơn chấm công để trống (lỗi hiện trong form, 0 toast đỏ), gửi một đơn nghỉ phép, duyệt đơn, tạo đề nghị, thông báo, việc cá nhân, lịch, đặt phòng đủ 3 tab, sơ đồ tổ chức, quét mã, AI, `← Quay lại` về đúng danh sách.

## 4. Đối chứng PC 1440×900

- CSS áp dụng từ 1024px: backend **28.992 khối** và trang đăng nhập **2.825 khối**, giống hệt trước khi sửa.
- Đo khung từng phần tử, mã gốc và mã mới chạy liền nhau trên cùng dữ liệu: **105/109 màn hình trùng khít** (39.113 khung).
- Bốn màn lệch không do bản sửa: lịch sử đăng nhập thêm dòng; vạch giờ hiện tại ở lịch; phòng họp tự cuộn tới giờ hiện tại; `loai-qua-trinh` có độ rộng cột do Odoo tính lại mỗi lần tải (mã gốc cho cả 928px và 1008px).

## 5. Kiểm tra kỹ thuật

| Kiểm tra | Kết quả |
| --- | --- |
| Biên dịch SCSS, cú pháp JS/XML, `git diff --check` | Đạt |
| Test Odoo của 11 module trên bản sao DB sạch | 469 test: 455 đạt, 14 lỗi; **cả 14 lỗi y hệt trên mã gốc** |
| `ASYNC-LIFECYCLE-001` (Node) | 24/24 đạt |
| `ASYNC-LIFECYCLE-001` (trình duyệt, 2 phiên) | 21 tình huống, 0 lỗi |
| HOOT `tp_web_home`, `tp_hr_workspace`, `tp_branding` | 79/113 đạt; **34 lỗi trùng khớp hoàn toàn với mã gốc** |
| Hình học nút AI | 5/5 đạt |

14 lỗi có sẵn: 8 test kỳ vọng dữ liệu hoặc quyền cũ (xóa nhân viên, đổi đăng nhập, ảnh, xuất Excel), 1 test nghỉ phép/công tác, 1 test chọn ngày "hôm nay + 10" rơi vào Chủ nhật, và 4 test trình duyệt dừng ở đúng cùng một dòng trên cả hai bản mã.

Lần chạy đầu trên `tp_tanphat_test` không dùng được: ba nhân viên QA chiếm mã TP995–TP997 và DB còn mã cũ trùng dữ liệu mẫu, nên nhiều lớp test không khởi tạo được. Kết quả trên lấy từ bản sao đã dọn mã trùng, chạy trong cụm Postgres tạm.

## 6. Phiên bản

`tp_digital_office 20.0.2.4.3`, `tp_enterprise_governance 20.0.1.1.1`, `tp_enterprise_ops 20.0.2.3.1`, `tp_equipment 20.0.2.0.1`, `tp_hr_attendance 20.0.6.0.10`, `tp_hr_workspace 20.0.1.35.1`, `tp_partner 20.0.3.1.1`, `tp_personal_tools 20.0.2.5.1`, `tp_request 20.0.2.9.6`, `tp_web_home 20.0.5.3.1`, `tp_web_login 20.0.2.5.2`.

## 7. Giới hạn

- Chưa thử trên iPhone hay Android thật; vùng an toàn và bàn phím ảo chỉ kiểm qua CSS và giả lập.
- Camera quét QR không kiểm được trong trình duyệt giả lập.
- Thiết bị cảm ứng rộng từ 1024px trở lên vẫn gặp lỗi lịch cao 0px, vì phạm vi này không cho đổi giao diện từ 1024px.
- Nút `Bộ lọc` hiện số tiêu chí; chip gỡ từng tiêu chí chỉ có ở màn hình vốn đã có chip.
- Trang đăng nhập ở 768px giữ ô nhập 15px như cũ, vì chuẩn 16px chỉ áp dụng tới 767.98px.
- Màn hình sau đăng nhập chỉ kiểm trên bản local; DEV và Production kiểm trang đăng nhập, bundle, log và số liệu.

## 8. Phát hành

DEV `07be78e2`; Production `rel-20261224-003`, sao lưu `20261224T152413`. Biên nhận: `CHG-20261224-006`.
