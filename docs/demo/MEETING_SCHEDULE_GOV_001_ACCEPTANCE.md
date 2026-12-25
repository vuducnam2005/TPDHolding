# Nghiệm thu MEETING-SCHEDULE-GOV-001 — Đặt lịch họp và công tác (CHG-20261225-010)

Module: `tp_personal_tools 20.0.3.0.0`, `tp_web_home 20.0.5.4.0`, `tp_branding 20.0.2.15.0`, `tp_enterprise_ops 20.0.2.4.0`.

## 1. Vào từ đâu

Văn phòng số › bấm **Đặt lịch họp và công tác** để sổ ra 3 mục con; Admin tối cao và Admin hệ thống có thêm mục Cài đặt. Bấm vào nhóm chỉ mở/đóng, không chuyển trang.

| Mục con | URL | Tab nhỏ trong trang |
|---|---|---|
| Tổng quan | `/app/van-phong-so/lich-hop-cong-tac?muc=tong-quan` | Biểu đồ điều hành · Lịch công tác tuần (`?muc=lich-co-quan`) |
| Đặt lịch họp | `…?muc=phong-hop` | Phòng họp trong công ty · Công tác, họp bên ngoài (`?muc=ngoai-cong-ty`) |
| Lịch họp của tôi | `…?muc=cua-toi` | Không có |
| Cài đặt (Admin tối cao, Admin hệ thống) | `…?muc=cai-dat` | Phòng họp · Trường thông tin (`?muc=truong-thong-tin`) |

- `/app/van-phong-so/lich-hop-cong-tac/<id>` mở thẳng một lịch.
- URL cũ `/app/van-phong-so/dat-phong-hop` và `/app/dat-phong-hop` tự chuyển sang URL mới.
- F5 và nút Quay lại giữ đúng mục và đúng tab nhỏ.

## 2. Quy tắc

- **Một nguồn dữ liệu** `calendar.event`, không có bảng đặt lịch riêng. Khóa phòng `SELECT … FOR UPDATE` và quy tắc trùng của OFFICE-ROOM-002 giữ nguyên.
- **Trong công ty** bắt buộc chọn phòng. **Ngoài công ty** không giữ phòng; bỏ trống địa điểm thì hiện “Ngoài công ty (Chưa ghi địa điểm cụ thể)”.
- **Trạng thái** tính theo giờ thực: Sắp diễn ra, Đang họp/Đang công tác, Đã hoàn thành (hết giờ hoặc bấm hoàn thành), Đã hủy.
- **Mỗi người tham gia** (có tài khoản) nhận 1 thông báo trong hệ thống và 1 việc cá nhân; lịch hiện trong Lịch làm việc. Đổi giờ hoặc địa điểm thì báo lại; đổi tên chỉ cập nhật việc; hủy thì báo và lưu trữ việc.
- **Chuỗi lặp:** báo 1 lần; chỉ tạo việc cho các buổi trong 14 ngày tới, phần sau được bù khi mở Việc cá nhân.
- **Không gửi email** ra ngoài khi tạo, sửa, hủy, nhắc lịch.
- **Lịch riêng tư** của người khác chỉ hiện “Khung giờ bận”. Lịch công tác tuần, bản in, Excel và màn hình sảnh che cả với chính người tham gia.
- **Người chủ trì** để trống thì người tổ chức được coi là chủ trì.

## 3. Cài đặt phòng họp

| Vai trò | Mục Cài đặt | Danh mục phòng họp trong trang Đặt lịch họp |
|---|---|---|
| Admin tối cao, Admin hệ thống | Có | Nút dẫn sang Cài đặt |
| Admin nghiệp vụ | Không; gõ thẳng URL sẽ về Tổng quan, máy chủ từ chối | Giữ như trước: thêm, sửa phòng, không có trường tự thêm |
| Nhân viên | Không | Không |

- **Phòng họp:** tên, mã, sức chứa, vị trí, thiết bị, thứ tự, đang dùng/ngừng dùng và các trường tự thêm. Ngừng dùng phòng còn lịch sắp tới thì hỏi lại; lịch đã có được giữ.
- **Trường thông tin:** chữ ngắn, đoạn văn, số, có/không, danh sách chọn, ngày; tối đa 30 trường mỗi công ty. Loại không đổi được sau khi tạo. Ẩn trường thì dữ liệu vẫn giữ; xóa trường thì hỏi lại và nêu số phòng mất dữ liệu.
- Trường bật “Hiện cho người đặt phòng” xuất hiện trong biểu mẫu đặt lịch và khi rê chuột vào tên phòng ở sơ đồ.

## 4. Kiểm tra đã chạy (25/12/2026, CSDL thử riêng trên máy phát triển)

| Nhóm | Kết quả |
|---|---|
| `TestScheduleGov` | 15/15 |
| `TestRoomSettings` (quyền 4 vai trò, 6 loại trường, thứ tự, ẩn, xóa) | 6/6 |
| `TestRoomBooking`, `TestMeetingParticipantsAndEmail` | 20/20 |
| `TestPersonalToolsSuite`, `TestSecQa001PersonalToolsSecurity` | đạt |
| `tp_web_home`, `tp_enterprise_ops` | 30/30, 36/36 |
| `tp_branding` (`TP_ENV_MODE=production`) | 48/48 |
| `tp_data_admin`, `tp_admin_delegation` | 0 lỗi, 60/60 |
| Tranh chấp phòng 2 kết nối (`scripts/tests/room_booking_concurrency.py`) | tất cả ca đạt, 0 lịch chồng nhau |
| Playwright luồng 3 người (PC + điện thoại) | 36/36 |
| Playwright URL, in, Excel, màn hình sảnh, 6 cỡ màn hình 360–1920 | 30/30 |
| Playwright 3 mục con, F5/Quay lại, Lịch họp của tôi, giảm chuyển động | 27/27 |
| Playwright Cài đặt: 3 vai trò, thêm/sửa/xóa, 5 cỡ màn hình | 33/33 |
| Nâng cấp hai lần liên tiếp | `rc=0`, 0 ERROR |

Ảnh và kịch bản nằm ở `.local/meeting-gov-001/` (không đưa vào Git).

## 5. Giới hạn

- Trường tự thêm chỉ áp dụng cho phòng họp, chưa áp dụng cho lịch họp.
- Lịch đặt phòng có trước khi nâng cấp được gán “Trong công ty” nhưng không tạo việc cá nhân hồi tố.
- Trên thanh bên, “Tổng quan” cũng là tên một mục của “Đề xuất và Phê duyệt”; hai mục nằm trong hai nhóm khác nhau.

## 6. Biên nhận phát hành (25/12/2026)

| Hạng mục | DEV | Production |
|---|---|---|
| Bản phát hành | `dev-7e283938` | `rel-20261225-004` |
| Commit | `7e28393802f8ae94377482f204fdd93ffae0f268` | cùng commit |
| Nâng cấp module | `rc=0`, 0 ERROR | `rc=0`, 0 ERROR |
| Gói CSS/JS | 200 | 200 qua `https://tpdholding.vn` |
| Email từ lịch họp | 0 | 0 (`mail.mail` 1058 trước và sau) |

- **Sao lưu Production** `C:\TANPHAT-backups\prod-env\20261225T131917`: dump SHA-256 `4EB4CF922F19694ADFFA3C4C6E28CB2607CE72B9AE80095D2E4D09BFFB10F623`, filestore SHA-256 `605A8D5F929A4DFFFD3A77353DCD83125B8990D9C3AAB9269AB4DD5E66DCD7CA`. Gói mã nguồn SHA-256 `185A1E486C637424A47E1E16EBC5455649D7F3C1642CED99FA94D9873D044673`.
- **PRE bằng POST trên Production:** 72 tài khoản, 46 nhân viên, 4 lịch (cùng mã băm nội dung), 1 phòng (cùng mã băm), 51 việc, 31 đề xuất, 3363 tin nhắn, 18 thông báo.
- **DEV, trình duyệt:** 27/27 với một nhân viên và một Admin hệ thống tạm; dữ liệu thử đã dọn, số lịch, việc, thư và phòng về đúng ban đầu.
- **Production, chỉ đọc:** 52 tài khoản, mỗi tài khoản 6 hàm của các trang, 312 lượt, 0 lỗi, chậm nhất 0,08 giây. 3 tài khoản quản trị cấp cao dùng được Cài đặt; 49 tài khoản còn lại không thấy và bị máy chủ từ chối.
- **Hạ tầng trước và sau:** `tp-9router` 200, không khởi động lại (`StartedAt` 21/12). VPS `admin`: Hyper-V không liệt kê máy ảo nào cả trước và sau phát hành; nhật ký Hyper-V ghi máy này tắt lúc 17/12/2026 18:49, không liên quan đến đợt này. Không có thao tác nào trên Hyper-V, máy chủ không khởi động lại.

## 7. Chỉnh theo góp ý sau khi dùng thật (CHG-20261225-014, 25/12/2026)

| Góp ý | Cách làm | Cách kiểm |
|---|---|---|
| Phần giờ chạy theo thời gian thực | Đồng hồ góc phải chạy từng giây, có thứ và ngày | Mở trang bất kỳ của chức năng, nhìn 5 giây |
| “Địa điểm” chỉ hiện số 4, dễ hiểu nhầm | Đặt lịch họp › Phòng họp trong công ty: bộ lọc “Phòng họp” liệt kê tên phòng; vị trí ghi “Vị trí 4” | Mở danh sách chọn, chọn một phòng: sơ đồ còn đúng phòng đó |
| Tổng quan chưa đẹp, đưa biểu đồ lên trên, thu gọn 6 mục | Ba biểu đồ tròn ở hàng đầu, sáu số liệu trên một dải nhỏ bên dưới | Bấm một phần vòng tròn hoặc một số liệu: danh sách phía dưới lọc theo |

- Muốn hiện tầng rõ hơn, Admin vào **Cài đặt**, sửa ô “Vị trí / Tầng” của phòng thành ví dụ “Tầng 4”.
- **Đã chạy trên CSDL thử riêng:** 85 test Odoo 0 lỗi; Playwright 36/36, 30/30, 27/27, 33/33 (kịch bản cũ) và 36/36 (kịch bản mới: đồng hồ, biểu đồ, lọc phòng theo tên, bàn phím, giảm chuyển động, 6 cỡ màn hình từ 360 đến 1920 px).
- **Ghi nhận:** một số lượt chạy trên máy phát triển Windows bị “user is not connected” do đọc file phiên đúng lúc ghi đè. Lỗi này đã đo trước đó: chỉ có trên Windows, 0/19.000 lượt trên DEV Linux. Các kịch bản được chạy lại trọn vẹn và đạt.

**Biên nhận phát hành (`CHG-20261225-015`):**

| | DEV | Production |
|---|---|---|
| Bản phát hành | `dev-484c9cf1` | `rel-20261225-007` |
| Commit | `484c9cf19261b62591b6ef87ad889a583e23c2cf` | cùng commit |
| Triển khai `tp_personal_tools 20.0.3.1.0` | `rc=0`, health 200 | `rc=0`, health 200 |
| Gói CSS/JS | dựng xong, 0 lỗi CSS | 200 qua `https://tpdholding.vn` |

- **DEV, trình duyệt:** 16/16 với một nhân viên QA ở 1440 và 390 px, chỉ xem; tài khoản đã lưu trữ lại, số lịch, việc và thư không đổi.
- **Production:** sao lưu `C:\TANPHAT-backups\prod-env\20261225T141149`, dump SHA-256 `2D5495F1B21A19EA37DAEAF0C5D132A227C23D2971811C08C69477209A9D7B34`, filestore SHA-256 `10FADA0030D4F83E058295734BE88A6B5383C993F06A15AEFCC3E771E8D0B002`; gói mã nguồn SHA-256 `92891340E1361696A7561CA76636F9580B104139527BFB57E1019724EE3A6A8F`. Số liệu trước và sau giống nhau (72 tài khoản, 4 lịch, 1 phòng, 51 việc, 1058 thư). 312 lượt đọc bằng 52 tài khoản, 0 lỗi, chậm nhất 0,11 giây. Log 0 ERROR.
- **Hạ tầng:** `tp-9router` 200 và không khởi động lại; không thao tác Hyper-V; máy chủ không khởi động lại.
