# Biên bản kiểm chứng ANN-UI-002 — Trung tâm Thông báo mới và nhiều tệp đính kèm

- **Mã thay đổi:** `CHG-20261202-013` (`tp_digital_office` `20.0.2.0.0 → 20.0.2.1.0`; `tp_web_home`, `tp_branding` không đổi mã).
- **Thiết kế:** [ANN_UI_002_DESIGN.md](../ui/ANN_UI_002_DESIGN.md) · **Quyết định:** [DEC-074](../DECISIONS.md) · **Deploy/rollback:** [runbook](../../ops/runbooks/ANN_UI_002_DEPLOY_AND_ROLLBACK.md).
- **Môi trường kiểm:** `tp_tanphat_test` cổng `18079`, chỉ tài khoản giả (`ann.sender`, `ann.recv1`, `ann.recv2`, `ann.out`, phòng "Phòng Thử nghiệm Thông báo (ANN-UI-002)") và tệp giả trong `.local/ann-ui-002/fixtures`. DB test được khôi phục về bản chụp trước khi kiểm.

## 1. Thay đổi chính

| Phần | Trước | Sau |
| --- | --- | --- |
| Danh sách | Thẻ lớn mỗi dòng, mở sẵn thông báo đầu và đánh dấu đọc; bộ lọc dàn trải | Hàng gọn (tiêu đề đậm, trích 2 dòng, người phát, thời gian, mức độ, trạng thái, kẹp giấy + số tệp), chấm xanh cho chưa đọc; hàng lọc gọn + "Bộ lọc nâng cao (N)", chip lọc + "Xóa bộ lọc"; không tự mở/đánh dấu đọc; bộ lọc/trang/cuộn giữ qua chi tiết, F5, Back/Forward |
| Soạn | Hộp nhỏ, 1 tệp/lần, tệp phải chọn sau khi lưu | Trang rộng 2/3–1/3 (`/thong-bao/tao-moi`), editor có toolbar và làm sạch khi dán từ Word, người nhận Cá nhân/Phòng ban/Toàn công ty có tìm kiếm, chip, số người nhận, "Xem danh sách người nhận", cảnh báo tài khoản không nhận được; Lưu nháp / Xem trước / Phát; trạng thái lưu trung thực; cảnh báo rời trang |
| Đính kèm | `input` đơn, không tiến độ, lỗi chung chung | Vùng kéo thả, nhiều tệp nhiều đợt, hàng đợi "Chờ tải" trước khi có nội dung, tiến độ thật, Xem/Bỏ/Thử lại/Hủy theo dòng, tên dài giữ đuôi, ảnh thu nhỏ, cảnh báo trùng; 20 MB/tệp, 20 tệp, 100 MB/thông báo (một nguồn ở backend) |
| Phát | Một bước, có thể phát khi tệp chưa xong | Kiểm tra → lưu nháp → tải hết tệp → server kiểm (`tp_announcement_publish_check`) → hộp xác nhận "Phát cho N người · K tệp" → phát 1 lần (`publish_token`); mất phản hồi thì gửi lại an toàn |
| Chi tiết | Nội dung tràn ngang, tệp là liên kết trần | Khổ đọc ~72 ký tự, line-height 1.6; lưới tệp với "Xem trước" (PDF qua PDF.js nội bộ, ảnh qua lightbox) và "Tải xuống" riêng; Word/Excel/PowerPoint chỉ tải; khu xác nhận đã đọc rõ ràng |
| Đã gửi / quản trị | Thẻ KPI, bảng hẹp | Bảng Tiêu đề · Đối tượng · Thời gian phát · Tệp · Tiếp nhận · Trạng thái · Thao tác; theo dõi người nhận có lọc nhanh; Quyền phát dạng dải trạng thái + bảng, ghi rõ "quyền phát không phải quyền quản trị" |
| Phiên bản | Thay nội dung, tệp cũ mất khỏi lịch sử | "Cập nhật phiên bản": Giữ/Bỏ từng tệp cũ, thêm tệp mới, lý do; phiên bản cũ giữ bản sao tệp; thu hồi chặn người nhận tải mọi tệp |
| Bảo mật | Tệp đã bỏ vẫn đọc được qua `/web/content` | Tệp bị bỏ mất `res_id` (chỉ người tải lên đọc); migration áp cho dữ liệu cũ; MIME xác định từ nội dung; không trình xem ngoài |

## 2. Kết quả kiểm tự động

- **Tĩnh:** `ruff check` sạch trên mã Python đã sửa; `node --check` sạch 3 tệp JS mới/sửa; `git diff --check` sạch.
- **Odoo:** `-u tp_digital_office,tp_web_home,tp_branding --test-tags /tp_digital_office,/tp_web_home,/tp_branding` trên `tp_tanphat_test`: **`0 failed, 0 error(s) of 67 tests`** (gồm 9 test mới `TestAnnouncementFiles`: chính sách MIME/kích thước theo nội dung; tải lên nháp idempotent theo `upload_key` và có giới hạn; phát kiểm tệp trước khi ghi; `draft_token` và bỏ tệp khỏi nháp; phiên bản giữ lịch sử và chỉ nhận tệp dàn dựng của chính mình; mất quyền chặn tải lên, thu hồi chặn tệp; xem trước không ghi; tuyến HTTP tải lên/tải xuống và chặn URL trực tiếp; phát lại qua composer không trùng). Migration `20.0.2.1.0` chưa có test riêng: đã chạy khi `-u` trên DB test (`0` dòng cần tách); quy tắc tách `res_id` trùng với hành vi bỏ tệp đã có test, và deploy ghi số dòng ứng viên trước/sau.
- **Playwright Chromium A–Q:** xem mục 3 (`.local/ann-ui-002/e2e.cjs`, kết quả `evidence/e2e/results.json`).

## 3. Kiểm chứng A–Q (Playwright, tài khoản giả)

| Ca | Nội dung | Kết quả |
| --- | --- | --- |
| A | Chọn tệp trước khi nhập nội dung | PASS — 2 tệp "Chờ tải", trạng thái "2 tệp chỉ có trong trình duyệt, chưa lưu"; không báo lỗi, không tạo bản ghi |
| B | Kéo thả nhiều tệp, thêm đợt khác | PASS — vùng thả sáng khi kéo, đợt 2 cộng thêm, cảnh báo trùng tên + dung lượng trên dòng |
| C | Lưu nháp, mở lại | PASS — "Đã lưu bản nháp lúc HH:MM", F5 tại `/tao-moi` mở lại đủ 4 tệp, phòng ban và yêu cầu xác nhận |
| D | Phát PDF + Word + Excel + ảnh | PASS — hộp xác nhận "4 tệp", phát 1 lần, thông báo "Đã phát thông báo tới 2 người kèm 4 tệp." |
| E | Người nhận xem/tải đủ tệp | PASS — 4/4 tệp tải về khớp SHA-256 với tệp gốc; tên tệp trong lưới chi tiết không bị ép (≥ 80 px) |
| F | Tệp vượt 20 MB, HTML, rỗng, mất mạng | PASS — lỗi đúng dòng tệp; Phát bị chặn, nêu tệp lỗi; bản nháp không đổi |
| G | Thử lại không nhân bản | PASS — sau mất mạng, Thử lại → 1 bản trên máy chủ |
| H | Bỏ tệp lỗi rồi phát (mất phản hồi lần đầu) | PASS — bấm lại → 1 thông báo, 1 phiên bản, đúng 1 tệp |
| I | Người ngoài mở URL tệp trực tiếp | PASS — tuyến riêng 404, `/web/content` 404, RPC chi tiết bị từ chối, trang chi tiết báo lỗi |
| J | Mất quyền khi đang soạn | PASS — sự kiện realtime hiện cảnh báo "Bạn hiện không có quyền phát thông báo", khóa Lưu/Phát/tệp; máy chủ từ chối kiểm tra phát; bản nháp giữ nguyên, 0 tệp |
| K | Cập nhật phiên bản | PASS — giữ 3, thêm 1, bỏ 1 → v2 có 4 tệp; v1 vẫn giữ 4 tệp, người nhận tải được tệp v1 (checksum khớp) |
| L | Thu hồi | PASS — người nhận 200 → 404 sau thu hồi, không còn tệp; người phát vẫn tải được |
| M | Xem trước | PASS — PDF trong PDF.js nội bộ, ảnh trong lightbox; Word chỉ "Tải xuống"; không có liên kết Google/Office viewer |
| N | Chuông, KPI, danh sách, trạng thái đọc | PASS — mở chi tiết mới ghi nhận đã xem; số chưa đọc KPI = chuông = danh sách (3 = 3 = 3); bấm xác nhận → "Cần xác nhận" 2 → 1; huy hiệu chuông chung ≥ số thông báo chưa đọc |
| O | F5, Back/Forward, URL chi tiết giữ bộ lọc | PASS — chip "Từ khóa: E2E", "Mức độ: Thông thường" giữ qua chi tiết, F5, Back/Forward; URL `/app/van-phong-so/thong-bao/<id>` |
| P | Desktop, mobile, zoom | PASS — 360, 390, 768, 960, 1024, 1152, 1366, 1440 px × danh sách/soạn/chi tiết (gồm tương đương zoom 125%/150%): không tràn ngang, không phần tử vượt khung |
| Q | Biên bản họp và tính năng khác | PASS — `/app/van-phong-so/bien-ban-hop` hiển thị bình thường, Trang chủ tải được, không lỗi console |

Lỗi tìm thấy khi kiểm và đã sửa trước khi commit:

- Thông báo thành công bị dính chữ ("ngườikèm 4tệp") vì bộ rút gọn JS của Odoo (`rjsmin`) xử lý sai template literal lồng nhau — đã bỏ cách viết lồng.
- Lưới tệp ở trang chi tiết 1440 px chia 4 cột hẹp làm tên tệp bị ép còn ".pdf" — thẻ tệp chuyển sang 2 hàng (tên/thông tin, rồi nút), cột tối thiểu 340 px; E2E bước E kiểm độ rộng tên.

Kết quả 17/17 ở trên là của một lần chạy trọn vẹn sau các sửa đổi này (`.local/ann-ui-002/logs/e2e7.log`).

## 4. Ảnh trước/sau

Ảnh chụp đối chiếu trên DB test (`before-*.png`, `after-*.png`, `e2e-*.png`) đã được gỡ khỏi working tree ở `SOURCE-CLEANUP-004` để giảm dung lượng repository (vẫn bảo toàn trong lịch sử Git tại commit `f8047311`).

## 5. Triển khai PC server

`CHG-20261202-014` — commit `f8047311`, PC server `tp_tanphat_dev`: backup `C:\TANPHAT-backups\ann-ui-002\20261202T223332\` (`tp_tanphat_dev.dump` `16.273.404` B, `17.704` dòng TOC, SHA256 `C89DF588A67E853D69A3B9557C635E1236666B74D6D302C4990CA3353B9423B7`; `filestore.tar.gz` `16.150.590` B, SHA256 `3F278736EDE207970E948572B318F83405F0D021AB03FB31B8B1FD689172F8F1`; `source-pre.tar.gz` `8.855.018` B); `git merge --ff-only f8047311` (`eddc85a2..f8047311`), tạm dừng chỉ `tp-odoo` và chạy `-u tp_digital_office --without-demo=True --no-http --stop-after-init --max-cron-threads=0` (`UPGRADE_RC=0`, `UPGRADE_ERROR_LINES=0`; migration `0` dòng cần tách vì server chưa có thông báo/tệp), `regenerate_assets_bundles()` + biên dịch `web.assets_web`/`web.assets_frontend` (`css_errors=[]`), chỉ khởi động lại `tp-odoo` (`/web/health` `200`, `POST_RESTART_ERROR_LINES=0`). `PRE_SNAP == POST_SNAP` `39|12|0|0|0|0|0|0` (nhân sự|user|thông báo|người nhận|quyền phát|biên bản|tệp TB|tệp TB có res_id), `tp_digital_office` `20.0.2.0.0 → 20.0.2.1.0`; `shell.js` sửa tay giữ nguyên (SHA256 `0895E6BC…123C`). Kiểm trên mã đã deploy bằng giao dịch ORM hoàn tác (`cr.rollback()`, Admin là người nhận duy nhất, tệp giả): tải 4 tệp (PDF/Word/Excel/PNG, MIME đúng theo nội dung), tải lại cùng `upload_key` không nhân bản, phát 1 người nhận · 4 tệp, gửi lại cùng `publish_token` → `already_published`, 1 dòng người nhận, phiên bản 1; người nhận đọc 4/4 tệp khớp SHA-256; người ngoài (không admin, không nhận) `can_download=False`; số bản ghi trước/sau `0/0` (lần chạy đầu dừng ở bước đối chiếu vì PowerShell đẩy stdin ASCII làm hỏng tên tệp tiếng Việt trong script — đã hoàn tác, sửa script sang ASCII + so checksum rồi chạy lại đạt). Public `https://tpone.tadic.vn`: `/web/health` `200`, `/dang-nhap` `200`, `/app/van-phong-so/thong-bao`, `/thong-bao/tao-moi`, `/thong-bao/1`, `/app/van-phong-so/bien-ban-hop` và `/tp_digital_office/attachment/tp.announcement/1/1` ẩn danh `303`; bundle `/web/assets/5ab414e/web.assets_web.min.js` (`200`, `10.221.979` B) có `TpAnnFileBox`, `AnnUploadQueue`, `TpAnnRichEditor`, `TpAnnAttachmentGrid`, `tp_announcement_publish_check`, `tp_announcement_upload_status`, thông báo phát không lồng template; `/web/assets/5b6b304/web.assets_web.min.css` (`200`, `2.006.404` B) có `.tp-ann-drop`, lưới tệp 2 hàng `minmax(340px, 1fr)`. `tp-postgres`, `tp-tunnel` không đụng; `9router` trên laptop `localhost:20128` vẫn chạy (`307`).

## 6. Giới hạn còn lại

- Trên bản deploy chỉ kiểm bằng giao dịch ORM được hoàn tác (`cr.rollback()`) với Admin làm người nhận duy nhất và kiểm public ẩn danh; không tạo thông báo/tệp giả, không đăng nhập thay người dùng. Luồng giao diện đầy đủ đã kiểm trên DB test.
- Tệp ghi trong lúc kiểm có hoàn tác để lại blob mồ côi nhỏ trong filestore server; Odoo tự dọn bằng `_gc_file_store`.
- Xem trước chỉ hỗ trợ PDF và ảnh; tệp Office phải tải xuống (cố ý, không gửi tài liệu ra dịch vụ ngoài).
- Danh sách và chi tiết không chia đôi màn hình trên desktop (xem mục 8 bản thiết kế).
- Sau cập nhật phiên bản không bắt xác nhận lại, một dòng có thể hiện cùng lúc "Chưa đọc" (chưa xem bản mới) và "Đã xác nhận" (đã xác nhận bản cũ) — đúng quy tắc phiên bản của SYS-ANNOUNCE-001, nhưng nhãn chưa ghi rõ "bản cũ".
