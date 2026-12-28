# Nghiệm thu `SUBSIDIARY-ORG-001` — Phân hệ "Công ty con" & Tách bạch cơ cấu phòng ban / nhân sự Công ty mẹ – Công ty con

- **Mã nhiệm vụ:** `SUBSIDIARY-ORG-001`
- **Mã thay đổi:** `CHG-20261228-003`
- **Phạm vi addon:** `tp_organization 20.0.3.0.0`, `tp_hr_workspace 20.0.2.0.0`, `tp_hr_attendance 20.0.6.1.0`, `tp_web_home 20.0.5.4.3`, `tp_branding 20.0.2.15.2`, `tp_personal_tools 20.0.3.2.1`, `tp_digital_office 20.0.2.4.6`.
- **Trạng thái:** Đang kiểm chứng DEV (`127.0.0.1:8079`) → Phát hành Production (`https://tpdholding.vn`, ủy quyền `USER-STANDING-20261208-TPD-AUTO`).

## 1. Kiến trúc dữ liệu & Nguyên tắc bảo toàn hệ sinh thái

1. **Không tách vỡ `res.company` kỹ thuật:** giữ nguyên 1 `res.company` (`Công ty cổ phần Tấn Phát`) để bảo toàn 100% dải mã `TP001..TP999`, luồng đồng bộ chấm công Tấn Phát (`tp_hr_attendance`, `tp-device-gateway`, `tp_request`) và các `ir.rule` liên phòng ban.
2. **Model mới `tp.subsidiary` (`tp_cong_ty_con`):** lưu danh mục Công ty con (`name`, `code` duy nhất theo `company_id`, `legal_name`, `tax_code`, `address`, `phone`, `email`, `director_employee_id`, `color`, `sequence`, `notes`, `active`), chặn xóa vật lý khi còn phòng ban/nhân sự liên kết (`UserError`), quyền đọc `base.group_user` và quyền ghi chỉ `hr.group_hr_manager` / Admin.
3. **Liên kết tường minh trên `hr.department`, `hr.employee`, `hr.employee.public`:**
   - `hr.department.tp_subsidiary_id` (`False` = phòng ban Công ty mẹ; giá trị cụ thể = phòng ban Công ty con), ràng buộc cha–con cùng đơn vị (`ValidationError`), tự kế thừa `tp_subsidiary_id` khi tạo phòng ban con, cho phép trùng tên phòng ban hợp lệ giữa các đơn vị khác nhau.
   - `hr.employee.tp_subsidiary_id` và `hr.employee.public.tp_subsidiary_id` (stored column tự expose vào view `hr_employee_public`), tự đồng bộ theo `department_id.tp_subsidiary_id` và kiểm nhất quán `@api.constrains`.
4. **Migration idempotent (`tp_organization/migrations/20.0.3.0.0/post-migrate.py`):**
   - Khôi phục `res.company.name = 'Công ty cổ phần Tấn Phát'` nếu từng bị ghi đè nhầm bằng tên công ty con.
   - Khởi tạo 3 công ty con chuẩn: **`XN22.12`**, **`Công nghệ`** *(chuẩn hóa từ `TADIC`)*, **`TACICO`**.
   - Tách toàn bộ cây phòng ban `XN22.12` (5 bộ phận, 44 nhân sự) ra khỏi phòng vỏ `XN22.12` (gỡ tiền tố `"XN22.12 / "` khỏi `complete_name`, lưu trữ phòng vỏ cũ), chuyển sạch `TADIC` → `Bộ phận Công nghệ` (`Công nghệ`) và `TACICO` → `Bộ phận TACICO` (`TACICO`), gán Giám đốc tương ứng.

## 2. Giao diện & Liên thông phân hệ

- **Màn hình mới `Tổ chức › Công ty con` (`/app/nhan-su/cong-ty-con`):** Header Công ty mẹ + KPI hệ sinh thái + lưới thẻ & bảng Công ty con + nút thao tác nhanh 1 chạm (*Nhân sự* / *Phòng ban* / *Sơ đồ tổ chức* / *Chi tiết*) + hộp thoại `+ Thêm công ty con` dùng `InlineErrors` + `saveError` (`0` toast `danger`).
- **Thanh chuyển phạm vi đơn vị (`TpHrUnitScopeBar`):** hiển thị trên *Danh sách nhân viên*, *Hồ sơ cần bổ sung*, *Nhân viên lưu trữ*, *Chưa có tài khoản*, *Phòng ban và đơn vị*, *Tổng quan Nhân sự* và *Sơ đồ tổ chức và quản lý*. Mặc định chọn **`Công ty cổ phần Tấn Phát`** (`tp_subsidiary_id = False`), giữ nguyên tab đơn vị khi `Xóa bộ lọc`, tự lọc dropdown Phòng ban theo đơn vị, tự điền `default_tp_subsidiary_id` khi thêm mới, và hiển thị badge `Đơn vị` + nhãn ghép khi ở tab `Toàn hệ sinh thái`.
- **Chấm công & Bộ chọn Họp / Thông báo:** bổ sung bộ lọc `Đơn vị` (mặc định `Tất cả hệ sinh thái`) trên *Bảng chấm công*, *Tổng quan chấm công* & xuất Excel công; hiển thị tên phòng ban kèm đơn vị (`XN22.12 · Bộ phận Văn phòng`, `Công nghệ · Bộ phận Công nghệ`, `TACICO · Bộ phận TACICO`) trên bộ chọn mời họp và gửi thông báo.

## 3. Kiểm chứng tự động & Đối soát dữ liệu

*(Sẽ được cập nhật đầy đủ số liệu DEV, Odoo test suite, diễn tập migration 2×, Playwright 5 viewport và biên nhận Production sau khi hoàn tất bước chạy thực tế.)*
