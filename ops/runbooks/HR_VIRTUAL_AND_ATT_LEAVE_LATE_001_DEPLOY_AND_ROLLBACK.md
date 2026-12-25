# Runbook Triển khai & Rollback — Phòng ảo Nhân sự & Đơn nghỉ phép / Đi muộn trong Chấm công (`DEC-080`, `CHG-20261207-001`)

> **Trạng thái phát hành (`DEC-077`):** Đã triển khai và xác minh sạch trên cả **DEV/REVIEW (`tp-dev-odoo`, `127.0.0.1:8079`, `45542785`)** lẫn **PRODUCTION (`https://tpdholding.vn`, `tp-prod-odoo`, `rel-20261207-001` / `d7b5817a`)** theo lệnh trực tiếp **`"deploy tpd"`** ngày `07/12/2026`.

---

## 1. Phạm vi kỹ thuật & Migration

- **Các addon nâng cấp:**
  - `tp_organization` → `20.0.2.4.0` (cột `hr_department.tp_department_kind`, default `'standard'`, không đổi dữ liệu 13 phòng ban hiện hữu).
  - `tp_hr_workspace` → `20.0.1.25.0` (view/search/filter/hierarchy/overview/export cho Phòng ảo).
  - `tp_hr_attendance` → `20.0.4.0.16` (tích hợp nghỉ phép nửa ngày/cả ngày, đi muộn có phép vs vượt phép, nhóm sidebar `Yêu cầu chấm công`, nút tạo đơn nhanh tại `Công của tôi`).
  - `tp_request` → `20.0.2.6.0` (mẫu `HR_LATE_ARRIVAL`, chuẩn hóa bước duyệt 1 cấp `direct_manager_and_system_admins` / `any_one` cho `HR_LEAVE` & `HR_LATE_ARRIVAL` qua `migrations/20.0.2.6.0/post-migrate.py`, không đổi workflow bất kỳ loại đề nghị nào khác).
  - `tp_branding` → `20.0.2.8.0` (đăng ký route `/app/cham-cong/don-cua-toi`, `/app/cham-cong/can-duyet`, `/app/cham-cong/da-xu-ly`).
  - `tp_enterprise_ops` → `20.0.1.1.3` (cầu nối nghỉ phép/đi muộn an toàn cho báo cáo/đối soát).
- **Biên bản đã triển khai lên DEV/REVIEW (`07/12/2026`):**
  - Commit triển khai: `45542785` trên nhánh `dev`.
  - Lệnh đã chạy trên `server-pc`:
    ```powershell
    powershell -NoProfile -ExecutionPolicy Bypass -File C:\Projects\TANPHAT-ONE\scripts\tp_env_ctl.ps1 deploy-dev -Ref origin/dev -Modules tp_organization,tp_hr_workspace,tp_hr_attendance,tp_request,tp_branding,tp_enterprise_ops
    ```
  - Kết quả xác minh thực tế trên DEV:
    - `http://127.0.0.1:8079/web/health` → `200`, `X-TP-Env: dev-review`, `X-TP-Release: 45542785`.
    - `tp_tanphat_review`: `database.is_neutralized = True`; 6/6 addon `installed` đúng phiên bản; `hr_department` giữ nguyên `13` phòng ban ở trạng thái `standard`; `HR_LEAVE` và `HR_LATE_ARRIVAL` đều active với đúng 1 bước `(10, direct_manager_and_system_admins, any_one)`; đủ 4 menu `Yêu cầu chấm công`; `0` dòng `ERROR`/`Traceback`/`CRITICAL` trong log `tp-dev-odoo`.
    - `tp-prod-odoo` (`rel-20261206-002`, `20a7117b`), `tp-9router`, laptop `9router` (`localhost:20128`) và `retail_ai_*` hoàn toàn không bị tác động.

---

## 2. Truy cập môi trường DEV/REVIEW (`http://127.0.0.1:8079`)

Môi trường DEV chạy nội bộ tại `http://127.0.0.1:8079` trên `PAC-PC` (không đi qua tên miền công khai; `https://tpdholding.vn` chỉ trỏ `http://127.0.0.1:8069` Production). Khi cần mở DEV từ máy phát triển, dùng SSH port-forward tới `127.0.0.1:8079` và xác minh `/web/health` trả `X-TP-Env: dev-review`.

---

## 3. Biên nhận đã phát hành lên PRODUCTION (`07/12/2026`, lệnh `"deploy tpd"`)

- **Release tag & image bất biến:** `rel-20261207-001` (`d7b5817a1dcb466c3f757dd84c0d9ad797528cb6`) → `tanphat-one-prod:rel-20261207-001` (`chmod -R a-w`).
- **Sao lưu Production tự động trước nâng cấp:** `C:\TANPHAT-backups\prod-env\20261207T120423\` (`dump_bytes=10540390`, `toc_lines=17772`, `dump_sha256=152D8A0E2A72F46FF8D6C672662ECF7D4E737085B63CFF7A9AFBFF45BAC26F86`, `filestore_sha256=5B47155B47CCBC654D82314FF51B75410EFE6699FDD544AB6B383197A0F6DCA1`).
- **Xác minh hậu phát hành trên `https://tpdholding.vn` & `tp_tanphat_dev`:**
  - `PRE_SNAP == POST_SNAP == 14|39|12|20|1442|1` (`14` phòng ban `standard`, `39` nhân viên active, `12` user active, `20` đề nghị, `1.442` ngày công, `1` nguồn ENTI live, `database.is_neutralized=NULL`).
  - 6/6 addon `installed` đúng phiên bản (`tp_organization 20.0.2.4.0`, `tp_hr_workspace 20.0.1.25.0`, `tp_hr_attendance 20.0.4.0.16`, `tp_request 20.0.2.6.0`, `tp_branding 20.0.2.8.0`, `tp_enterprise_ops 20.0.1.1.3`), `UPGRADE_ERR_COUNT=0`, `PROD_ERR_COUNT=0`.
  - `/web/health` `200`, `/dang-nhap` `200`, `/app/cham-cong/don-cua-toi` & `/app/nhan-su/phong-ban` `303` (`X-TP-Env=production`, `X-TP-Release=d7b5817a`).
  - `tp-dev-odoo`, `tp-9router`, laptop `9router` (`localhost:20128` → `200`) và `retail_ai_*` giữ nguyên không gián đoạn.

---

## 4. Quy trình Rollback

### 4.1. Rollback DEV/REVIEW
- **Hoàn nguyên mã:** revert commit trên nhánh `dev`, push `origin dev` và chạy lại `deploy-dev`.
- **Hoàn nguyên dữ liệu DEV sạch từ Production (nếu cần làm mới):** chạy `scripts/tp_env_ctl.ps1 refresh-dev` (nhân bản online từ `tp_tanphat_dev` sang `tp_tanphat_review` kèm `odoo-bin neutralize`, `0s` downtime Production).

### 4.2. Rollback PRODUCTION (sau khi đã từng phát hành bằng `release-prod`)
- Dùng `scripts/tp_env_ctl.ps1 rollback -Target prod -ReleaseTag rel-20261206-002` để quay về image bất biến trước đó (`tanphat-one-prod:rel-20261206-002`); nếu cần khôi phục DB, chỉ thực hiện sau khi báo và được sự đồng ý của Admin hệ thống từ bản backup tự động tại `C:\TANPHAT-backups\prod-env\<timestamp>\`.
