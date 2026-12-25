# Chính sách giao bản liên tục DEV/REVIEW & PRODUCTION (cập nhật 08/12/2026)

> **Chỉ thị ưu tiên ngày 08/12/2026:** người dùng yêu cầu "bây giờ mọi thứ đều phải deploy lên tpd". Mỗi hạng mục đã giao, hoàn tất và kiểm tra đạt phải được commit/push đúng phạm vi và phát hành lên `https://tpdholding.vn`, **không chờ lệnh "deploy tpd" riêng**. DEV vẫn dùng để kiểm trước phát hành. Giữ backup, phiên bản cố định, bảo toàn dữ liệu, kiểm public và rollback. Không phát hành code dở/foreign diff. Căn cứ ủy quyền: `USER-STANDING-20261208-TPD-AUTO`.

> **Cập nhật quan trọng ngày 04–05/12/2026 (`ENV-SPLIT-001` / `DEC-077`):**
> Thay thế hướng dẫn cũ ngày 17/11/2026 về việc đẩy trực tiếp mọi thay đổi lên bản chính thức.
> - **“Làm đến đâu deploy đến đó”** nay **chỉ áp dụng cho bản phát triển DEV/REVIEW (`http://127.0.0.1:8079` [internal loopback], nhánh `dev`, DB riêng `tp_tanphat_review` sao chép nguyên bản từ `tp_tanphat_dev`)**.
> - **Bản ổn định PRODUCTION (`https://tpdholding.vn`, nhánh `main` + tag `rel-YYYYMMDD-NNN`, DB thật `tp_tanphat_dev`)** nhận mỗi hạng mục hoàn tất đã kiểm tra theo chỉ thị 08/12/2026, **không cần lệnh "deploy tpd" riêng**; không đưa commit hoặc thay đổi đang làm dở sang Production.

Xem kiến trúc chi tiết, sơ đồ, lệnh vận hành và rollback tại [TP_ENVIRONMENT_SPLIT_AND_RELEASE_RUNBOOK.md](TP_ENVIRONMENT_SPLIT_AND_RELEASE_RUNBOOK.md).

---

## 1. Luồng giao bản liên tục lên DEV/REVIEW (`http://127.0.0.1:8079`)

1. Đọc `PROJECT_STATUS.md` và kiểm tra `git status` thực tế; giữ nguyên checkpoint/diff của phiên khác, không `git add .`, không `git reset --hard`.
2. Thực hiện đúng scope, kiểm cú pháp (`ruff`, XML, `node --check`) và unit test liên quan.
3. Commit đúng file thuộc phạm vi trên nhánh `dev`, push lên `origin/dev`. Không đưa secret, dump, filestore hoặc dữ liệu nhân sự thật lên Git.
4. Deploy lên môi trường **DEV/REVIEW** trên `server-pc` bằng công cụ chuẩn:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File C:\Projects\TANPHAT-ONE\scripts\tp_env_ctl.ps1 deploy-dev -Ref origin/dev -Modules "<module_thay_doi>"
   ```
5. Kiểm tra trên DEV/REVIEW (`http://127.0.0.1:8079`): đăng nhập bằng tài khoản thực tế đã được nhân bản sang `tp_tanphat_review`, kiểm chức năng, phân quyền, giao diện desktop/mobile, console và bundle JS/CSS mới (mọi dữ liệu tạo/sửa thử chỉ nằm trong `tp_tanphat_review`).

---

## 2. Luồng phát hành lên PRODUCTION (`tpdholding.vn`)

Thực hiện khi hạng mục được giao đã hoàn tất và bản thay đổi đã kiểm tra đạt trên DEV/REVIEW. Chỉ thị thường trực 08/12/2026 là căn cứ phát hành, không cần xin lại quyền cho từng hạng mục. Chốt đúng phiên bản phát hành:

1. Hợp nhất đúng các commit đã duyệt sang `main` (không kéo theo commit đang làm dở trên `dev` nếu chưa nghiệm thu; nếu tách/cherry-pick thì phải kiểm lại chính gói release đó), tạo annotated tag `rel-YYYYMMDD-NNN` và push lên `origin`.
2. Trên `server-pc`, chạy lệnh phát hành Production tường minh (bắt buộc đủ `-ReleaseTag`, `-CommitSha`, `-ApprovedBy`):
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File C:\Projects\TANPHAT-ONE\scripts\tp_env_ctl.ps1 release-prod `
       -ReleaseTag rel-YYYYMMDD-NNN `
       -CommitSha <sha> `
       -ApprovedBy "USER-STANDING-20261208-TPD-AUTO" `
       -Modules "<module_can_upgrade>"
   ```
3. Công cụ tự động:
   - Backup nhất quán Production (`tp_tanphat_dev` + filestore + cấu hình) vào `C:\TANPHAT-backups\prod-env\<timestamp>\` kèm SHA256 & TOC.
   - Đóng gói `git archive <sha>` vào `C:\TANPHAT-prod\releases\<tag>\source` và build image bất biến `tanphat-one-prod:<tag>`.
   - Chạy migration đúng module (`--no-http --stop-after-init --max-cron-threads=0`), khởi động `tp-prod-odoo` trên `127.0.0.1:8069` và kiểm `/web/health` + `X-TP-Env: production`.
4. Kiểm tra không phá dữ liệu trên `https://tpdholding.vn` (không tạo nhân viên giả, không sửa công/phiếu thật để smoke). Nếu lỗi phát sinh do bản phát hành thì sửa hoặc rollback ngay theo runbook.

---

## 3. Nguyên tắc bảo toàn bắt buộc

- **Phát hành code không phải sao chép database:** tuyệt đối không đồng bộ dữ liệu thử, trạng thái phiếu thử hoặc quyền thử từ DEV sang Production; giữ nguyên mọi dữ liệu phát sinh trên Production.
- **Tách biệt vật lý trên `server-pc`:**
  - Production: `C:\TANPHAT-prod`, `tp-prod-odoo` (`127.0.0.1:8069`), `tp-postgres` (`127.0.0.1:5433`), DB `tp_tanphat_dev`, secrets thật tại `C:\TANPHAT-prod\secrets`.
  - DEV/REVIEW: `C:\TANPHAT-dev` + source `C:\Projects\TANPHAT-ONE` (`:ro`), `tp-dev-odoo` (`127.0.0.1:8079`), `tp-dev-postgres` (`127.0.0.1:5434`), DB `tp_tanphat_review` (role `tp_dev_app` không superuser, dữ liệu nhân bản cách ly từ `tp_tanphat_dev`, đã neutralize khóa tích hợp ngoài).
- **Bảo vệ dịch vụ dùng chung:** không tắt/can thiệp `9router` (`localhost:20128`), cụm `retail_ai_*`, Quick Tunnel cổng `8080`, hoặc Windows Service `Cloudflared`. Giữ nguyên local `18069` và `18079` trên laptop.
- **Bảo vệ VPS Hyper-V `admin`:** không truy cập/sửa VPS hay `C:\VMs\admin`, không reboot host/restart Docker Desktop hoặc WSL toàn bộ/can thiệp Hyper-V và mạng chung/thu hồi tài nguyên VPS. Đọc trạng thái VPS trước/sau khi thao tác server; nếu hành động cần thiết có thể ảnh hưởng VPS, dừng và chờ chỉ thị cụ thể.
- **Tài liệu thuần túy:** đồng bộ source/tài liệu, không build image, upgrade module hoặc restart ứng dụng khi không có thay đổi runtime. Chỉ thị phát hành không phải lệnh triển khai các batch đang dở.
- **Quản lý tệp trên `server-pc`:** giữ `.git/info/exclude` cho `start_docker.bat`, `run_cloudflared.bat`, `firewall.ps1`, `docker_up.log`; không sửa tay code trên server; giữ nguyên toàn bộ các bản backup trong `C:\TANPHAT-backups`.
