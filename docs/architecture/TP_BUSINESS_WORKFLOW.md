# TANPHAT ONE — Workflow nghiệp vụ và quy tắc chuyển trạng thái

**IDENTITY-ORG-001, 12/11/2026:** chuyển phòng hiệu lực ngay là action admin đúng
company tại chi tiết nhân viên. Input: target department/role/job/lý do/kiêm nhiệm/
bàn giao. Preview digest HR versions, quyền, target HEAD và việc đang phụ trách;
apply khóa, kiểm snapshot mới, savepoint đổi version + revoke/cấp quyền + audit +
session revision. Stale/race/retry hoặc audit lỗi bị từ chối/rollback. HEAD cũ luôn
revoke; HEAD đích có incumbent thì block; không tự cấp tiền/đổi owner/reviewer.
History/future không đổi scope current; đa công ty hoặc future khác phòng cần rà
riêng. Tên HR là chính thức; ảnh sync employee/user/partner duy nhất; không fallback
email cá nhân. [Nguồn field và guide](TP_IDENTITY_ORG_001.md).

**HR-POSITION-004, CHG-20261112-007:** thay entry list của CHG006: chỉ mở Đổi
chức vụ trong chi tiết nhân viên, ngay dưới tên. Mỗi company/department chỉ có
một HEAD active chưa thu hồi. Khi đã có người giữ vai trò, preview/apply bổ
nhiệm người khác báo tên và yêu cầu hạ trước; không tự thay thế. Hạ HEAD cũ
với lý do/preview/guard/thu hồi quyền/audit thành công rồi mới bổ nhiệm HEAD
mới. Unique index bảo vệ cả provisioning trực tiếp/reactivation/hai yêu cầu
đồng thời; snapshot thêm incumbent của phòng. Khóa account/hết hạn không tự
nhường vị trí chưa thu hồi. Đổi job HR riêng vẫn giữ quyền, không suy từ tên.

**HR-POSITION-003, CHG-20261112-006:** admin vào Đổi chức vụ từ list/đầu hồ sơ.
Nhánh job: chức vụ hiện tại → chọn chức vụ mới active đúng company/phòng hoặc
danh mục chung → lý do → preview → kiểm digest/snapshot/khóa employee-resource-
user-version → job và audit cùng transaction; quyền hệ thống giữ nguyên,
không yêu cầu nhân viên có account. Không tự suy thứ bậc chức vụ từ tên.
Nhánh role KH-KD giữ staff↔HEAD và guard cũ, có lựa chọn cập nhật chức vụ cùng
transaction. Phòng chưa có bộ quyền hoặc chưa account được giải thích rõ;
không giả lập quyền của phòng khác. Hủy chưa áp không ghi thay đổi.

**HR-ACCOUNT-ROLE-001, 12/11/2026:** admin đúng company tạo user mới + map
employee + mật khẩu + audit trong một transaction. CHG-20261112-005 thay bước
nhập mật khẩu riêng: xác thực admin native trước → form OWL nhập login/mật
khẩu/nhập lại → backend kiểm quyền/session 10 phút → lưu nguyên tử. Hủy chưa
lưu không tạo user. Đặt lại dùng cùng form với login chỉ đọc; hash/policy native.
Không có transition link/unlink user cũ. Guard native/import/resource giữ
identity; superuser migration là thao tác có kiểm chứng riêng.
Đổi staff ↔ HEAD: chọn role/lý do/job HR tùy chọn → xem trước snapshot nguồn
quyền → khóa và kiểm snapshot → áp role/job/session revision/audit nguyên tử.
Stale preview hoặc quyền quản lý riêng xung đột khi hạ thì dừng, không tự retry.
HEAD giữ scope/policy DEC-033, không tự cấp HR/Settings/ký/thanh toán. Khóa/mở
vẫn có lý do và vô hiệu phiên; archive HR độc lập. Xem [quyền](../security/HR_ACCOUNT_ROLE_001_SECURITY.md)
và [hướng dẫn admin](../demo/HR_ACCOUNT_ROLE_001_USER_GUIDE.md).

**HR-001, 11/11/2026 — CHG-20261111-002:** roster nhập vào `hr.employee/version`
qua batch `draft → preview → applied`. HR manager trong company chọn file,
xem lỗi/delta/mapping rồi gọi action áp dụng; không ghi trực tiếp kết quả/state.
Preview không tạo employee; checksum/sheet/dòng/actor/kết quả được giữ. Khóa
batch/company và unique database chống retry/trùng mã. Nguồn thay đổi phải rà
soát; chỉnh tay giữ nguyên và báo conflict; dòng độc lập an toàn được áp dụng
với số conflict rõ, không gọi toàn batch thành công hoàn toàn nếu còn lỗi.
Không xóa người vắng khỏi file kỳ sau. Mã đã cấp và lịch sử nhập không được sửa
bằng RPC thường. Lưu trữ/khôi phục hồ sơ chỉ HR manager, không tự khóa user hoặc
quyết định nghỉ việc; imported employee không hard-delete. Nạp scenario mẫu
qua public action bị chặn ở backend. Native `hr.version` là lịch sử hồ sơ;
ngày phiên bản không tự xác nhận ngày vào làm/hợp đồng. Cờ xác nhận riêng giữ
default gia đình/lương khác dữ liệu đã xác nhận, kể cả mức lương0 hợp lệ.
Liên kết tài khoản phải có bằng chứng danh tính và giữ quyền hiện hữu;
HR-001 không tự match alias, tạo39users hay cấp HR cho KH-KD. Xem
[acceptance](../demo/HR_001_ACCEPTANCE.md),
[hướng dẫn](../demo/HR_001_USER_GUIDE.md).

**KD-HEAD-001, 10/11/2026:** DEC-033 đã cho triển khai riêng quyền HEAD toàn
phòng KH-KD. Dev18069 đã áp role company/phòng có thời hạn và scope
động, can thiệp nháp có actor/reason/version/snapshot trước–sau; phân công và
nhận reviewer qua action có audit, không tự cấp grant hoặc bỏ bốn mắt cùng
vòng gửi. Reviewer hiện hành đi cùng inbox/báo cáo; file đã gửi vẫn khóa sau
rework, file mới ở nháp rework có thể lưu trữ có lịch sử. Xem
workflow as-built (`TP_KD_NATIVE_001_WORKFLOW.md`, đã lưu lịch sử Git)
và ma trận (`../security/KD_ACCESS_002_ROLE_MATRIX.md`, đã lưu lịch sử Git). **Full211/211 và dev apply/preservation đã đạt**, xem acceptance (`../demo/KD_HEAD_001_ACCEPTANCE.md`, đã lưu lịch sử Git).
Bốn vai khác, business acceptance/pilot và BASE/ký/hiệu lực/kế toán không được
delta này mở. Các đoạn CTR-001/CTR-002a bên dưới là baseline thiết kế/lịch sử;
không dùng để phủ định các slice native đã ghi riêng trong workflow KD.

Đây là blueprint cho workflow/action mới, không phải danh sách chức năng đã triển khai. Nền và CTR-001 đã kiểm chứng đọc project/hợp đồng theo quyền; CTR-002a có action draft/submit/return/rework hợp đồng trên database test với actor fixture (DEC-020). Action BASE/ký/hiệu lực và workflow giao khoán chưa có runtime.

Baseline chi tiết hiện hành cho Ban Kinh doanh/Kế hoạch:

- BIZ-001: workflow, BASE, state, ma trận quyền và cổng triển khai (`TP_KD_WORKFLOW_AND_PERMISSIONS.md`, đã lưu lịch sử Git).
- Bằng chứng nguồn và ca nghiệm thu giả lập (`TP_KD_EVIDENCE_AND_ACCEPTANCE.md`, đã lưu lịch sử Git).
- [BIZ-002 — bộ thiết kế nghiệp vụ, bản đồ A–M, workflow, dữ liệu/quyền, tích hợp và readiness](TP_BIZ002_DESIGN_PACKAGE.md).

Native fake-only NATIVE-DATA-003 (CHG-20261102-014, DEC-027) đã áp dụng trên dev18069: employee gửi expense `draft→submitted`, approver native khác actor duyệt `submitted→approved`; approved chỉ tạo receipt **draft**, chưa hoàn trả/post/payment. Actor/scope/hierarchy/domain/history/side effect trong [runbook](../demo/NATIVE_DATA_003_CONNECTED_OPERATIONS.md). Refuse có lý do→manager reset→employee sửa/gửi lại chỉ kiểm clone/rollback. Đây là workflow native đã có trên dữ liệu giả, không mở capability/state TP Contracts/BASE/ký/hiệu lực hoặc thẩm quyền thật. Managed-task progress giữ policy chặn, [TASK-001](RFC_TASK_001_MANAGED_TASK_PROGRESS.md) chờ quyết định.

Khi code phần KD/Contracts, đọc hai tài liệu này cùng database design. Các đề xuất tuyến tính cũ về hợp đồng bị thay bằng baseline BIZ-001; không lấy chữ approved làm bằng chứng đã ký/có hiệu lực.

## 1. Luồng tổng thể

~~~mermaid
flowchart LR
    A[Cơ hội / dự thầu] --> B[Hợp đồng / phụ lục]
    B --> C[Kế hoạch / giao việc / giao khoán]
    C --> D[Khảo sát / thiết kế / BIM / KCS]
    D --> E[Nghiệm thu]
    E --> F[Hóa đơn / thu chi / đối chiếu]
    F --> G[Hoàn thành / thanh lý / lưu]
~~~

Project có thể mở từ cơ hội/dự thầu; có đường giao trực tiếp, nhiều đợt thực hiện và tạm ứng. Đây không phải dependency bắt buộc giữa addon theo thứ tự menu. TP Documents liên kết hồ sơ xuyên suốt; TP Dashboard chỉ tổng hợp trong scope, không tạo quyết định phê duyệt.

**BASE giữ phê duyệt chính thức trong giai đoạn đầu.** TANPHAT ONE quản trị hồ sơ/rà soát và ghi nhận kết quả. Chưa có tích hợp BASE; không nhận approved từ frontend rồi tự coi là quyết định có thẩm quyền.

## 2. Nguyên tắc chung

- Mỗi đối tượng có workflow riêng. Review, quyết định BASE, chữ ký/hiệu lực và revision là các chiều khác nhau.
- Transition ở backend Odoo, transaction nguyên tử; frontend gọi command, không ghi state tùy ý.
- Kiểm actor/capability, company/project và department scope áp dụng, state trước, field/evidence và điều kiện sau.
- Nhật ký có actor/time/reason/request ID/version; người không có quyền tiền không thấy before/after tiền.
- Draft sửa theo quyền. Hồ sơ gửi đi/chốt giữ bất biến; correction/revision/void có lý do, không xóa bản cũ.
- Thu hồi bằng chứng BASE không tự đảo kế toán posted; cần quy trình xử lý tác động.
- Retry phải có idempotency hoặc được chứng minh an toàn; command nhạy cảm có version/concurrency check.
- Metadata/task không cấp quyền xem tiền hoặc tải bản hợp đồng có giá trị. Scope áp dụng cho RPC/native Odoo/API/export/attachment.
- Authority chưa biết thì lưu unconfirmed; không phát minh hạn mức hay quy chế bốn mắt. 1.000 VND trong Master chỉ là ngưỡng đối chiếu.
- Chứng từ kế toán/hóa đơn/tiền theo Odoo accounting; request/BASE approved không tạo tiền đã thu/chi.

## 3. Quyền hiện có và thiết kế mới

| Phần | Trạng thái |
| --- | --- |
| Project Reader và assignment reader/coordinator | Đã triển khai đọc project được phân công; coordinator hiện vẫn chỉ đọc |
| Platform Manager | Quản lý project metadata/catalog/assignment nền; không ngầm là reviewer/approver hợp đồng |
| KD_HEAD, PROJECT_OWNER, PLANNING, SUPPORT, TECHNICAL, FINANCE, EXECUTIVE | Preset đề xuất của BIZ-001, chưa thành group/XML ID |
| financial.read | Đã triển khai cho TP Contracts (CTR-001): `tp.project.grant` theo user + project, superuser cấp khi Q2 chưa chốt; Platform Manager/admin không có tiền mặc định |
| financial.draft_edit, contract.draft_edit, contract.submit, contract.review_commercial | Đã triển khai trên test (CTR-002a, CHG-20261028-014): grant theo project + phòng ban, chỉ superuser/fixture cấp; chưa cấp cho người dùng thật (Q2) |
| base_result.record/verify và các capability khác | Thiết kế, phải triển khai/test trong domain tương ứng |
| Người duyệt chính thức | Trên BASE theo văn bản thẩm quyền; không có quyền duyệt song song trong Odoo |

ACL/group rules Odoo có tính cộng quyền, global rules giới hạn giao nhau; không giả định role hạn chế tự thắng. Kiểm quyền theo capability/scope của record. Admin/superuser có khả năng truy cập kỹ thuật; dùng quản trị riêng/audit, API nghiệp vụ không sudo để né scope.

## 4. Project, contract và các đối tượng tiếp theo

- Project dự kiến draft → review → active/on_hold → completed/cancelled; chưa triển khai ngoài active flag chuẩn/tp_managed và assignment. Không thêm state chỉ để mở CTR-001.
- Hợp đồng giữ danh tính ổn định; version hồ sơ/review, approval reference, chữ ký, lifecycle và snapshot revision hiệu lực liên kết rõ. CTR-001 đã có các trường này ở dạng chỉ đọc. CTR-002a (chỉ test) thêm transition review: tạo/sửa draft, submit → `in_review`, return có lý do → `returned`, begin rework → `draft` và gửi lại; chưa có complete review, cancel, BASE, sign hay make_effective. Ánh xạ tên trạng thái nghiệp vụ sang field/giá trị trong code nằm ở mục 4.4 của workflow KD (`TP_KD_WORKFLOW_AND_PERMISSIONS.md`, đã lưu lịch sử Git).
- Phụ lục PKH là tổng giá trị mới ở phạm vi hạng mục/đơn vị được cập nhật; thiết kế snapshot đầy đủ phải ghép với phạm vi không đổi. Không cộng như delta.
- Giao khoán cấp 1 gồm thầu phụ công ty và khoán nội bộ; cấp 2 thuộc khoán nội bộ cha, cùng company/project, không cộng tổng lần hai.
- Sản lượng, nghiệm thu, hóa đơn, tiền và giữ lại tách riêng. Nghiệm thu cần căn cứ chuyên môn/bên ký; không mặc định mọi biên bản đều phải có một quyết định BASE riêng.
- Đề nghị thanh toán có workflow review/BASE riêng; thực trả/đối chiếu từ chứng từ tiền được phân bổ, gồm tạm ứng và trả nhiều đợt.
- Xem ma trận action/guard và quyền chi tiết tại tài liệu BIZ-001, không duy trì thêm bảng trạng thái cạnh tranh ở đây.

## 5. Cổng triển khai

| Phạm vi | Đầu vào tối thiểu |
| --- | --- |
| CTR-001 đọc | Baseline BIZ-001, typed schema, field/scope/attachment policy, test dữ liệu giả, API DTO — đạt trên dev (CHG-20261028-006) |
| Draft/submit/return trên test | Action matrix, capability, CSRF/version/idempotency/audit và negative tests — đạt trên `tp_tanphat_test` với actor fixture (CHG-20261028-014, DEC-020); chưa pilot |
| Xác minh BASE/hiệu lực pháp lý trên pilot | Văn bản thẩm quyền, phân công record/verify, hồ sơ BASE thực tế, quy tắc ngày và correction liên quan |
| Allocation/acceptance/finance/import | Quy chế và hồ sơ đại diện đúng domain; mapping/reconcile, owner nghiệp vụ nghiệm thu |

BIZ-001 hoàn tất phần phân tích, còn nghiệm thu chủ nghiệp vụ và Q1–Q8 theo cổng. Có thể làm read slice trước; không dùng việc còn thiếu hạn mức làm lý do ngừng mọi thiết kế/draft development độc lập.

Ưu tiên hiện tại: review BIZ-002 → hồ sơ đại diện/câu hỏi theo slice → người dùng quyết định chuyển code. Người dùng đã mở CTR-002a trên test (DEC-020); các phần CTR-002 còn lại và pilot theo thứ tự đề xuất trong [readiness BIZ-002](TP_BIZ002_ACCEPTANCE_AND_READINESS.md), không tự mở tiếp. Không tạo engine tổng quát hoặc reporting database trước khi có nhu cầu đã kiểm chứng.



IDENTITY-ORG-001 CHG-20261112-012: phiên bản hiện hành phải thuộc chính nhân viên; không chuyển lịch sử giữa nhân viên hoặc tạo version sai company. Native khởi tạo delegated version trước employee được giữ đúng initialbacklink; không cấp đường rebind hoặc đổi scope ngoài luồng chuyển phòng.

TP-REQUEST 20.0.2.5.0 (REQ-COMPLETE-001, CHG-20261202-007): bổ sung đầy đủ vòng đời nội bộ của `tp.request`: rút về nháp (`recall_to_draft`), nhân bản (`duplicate`), vô hiệu lực sau duyệt (`invalidate` bắt buộc lý do), lưu trữ (`archive`/`unarchive`), phân công người thực hiện (`action_assign_executor`), nhắc duyệt chống spam (`action_nudge_approver` cooldown 60 phút qua `last_nudged_at`), SLA tính theo ngày nghỉ công ty (`resource.calendar.leaves` với `resource_id=False`), ủy quyền duyệt tạm thời (`tp.request.delegation` tách rõ `acted_by_id` vs `acting_for_user_id`, chặn tự duyệt/ủy quyền nối tiếp/vượt cấp Admin và mất hiệu lực ngay khi thu hồi/hết hạn), trường nhập theo pha (`filled_by` = `requester`/`approver_step`/`executor` kèm `approved_amount` lưu tại `tp.request.step.field.value`), bản chụp bất biến theo chu kỳ gửi (`tp.request.version`) và audit diff từng trường (`tp.request.history` / lịch sử cấu hình loại đề nghị). Mọi chuyển trạng thái chạy qua backend transaction và kiểm optimistic concurrency (`expected_version`) + `SYSTEM_GUARDED_FIELDS`.

## Lịch làm việc và phòng họp — CHG-20261211-007

Room board và Calendar tiếp tục dùng một `calendar.event`; quyền organizer/invitee, privacy, khóa phòng và chính sách không email giữ nguyên. Form/card/board trả `write_date` dạng chuỗi UTC có microsecond; caller phải giữ nguyên token opaque khi sửa/hủy, không cắt đến giây. Token cũ bị rút gọn không khớp phải tải lại form. Caller cũ không truyền token vẫn được giữ contract; backend room lock và serialization retry tiếp tục chặn overlap. Event đã archive không nhận sửa từ form cũ; cancel lặp trên event đã archive trả kết quả hiện có sau kiểm actor, không notify lần nữa.

Create retry dùng cùng operation token suốt phiên form, kể cả lỗi validation/connection: lượt thất bại không có success log nên có thể sửa input rồi thử lại; lượt đã commit không được thành một create mới. Fingerprint mới bao gồm event values và employee roster, ngoài tiêu đề/slot/partners trước đây. Log token cũ được nhận diện bằng legacy fingerprint để trả lại event đã lưu; đây là đọc kết quả cũ, không sửa event theo các field không có trong fingerprint cũ. Room summary luôn lấy phòng/giờ hiện tại của event thật, kể cả replay sau khi lịch đã chuyển. Người dùng phải kiểm kết quả và mở sửa nếu cần thay đổi một lượt đã lưu; không tự gửi lại write sau reconnect. Token log không chứa password hoặc credential.

Response/catch/finally của form booking và danh mục phòng phải thuộc epoch còn hiệu lực. Đóng/mở form là phiên mới; callback của lượt trước không đóng/mở lại popup hoặc thay busy của lượt mới. Khả dụng cũ bị xóa ngay khi đổi slot, trước debounce; backend vẫn kiểm lại khi lưu. Metadata ảnh HR không được prefetch cùng public employee fields trong native calendar worklocation; không công khai metadata hoặc mở ACL để xử lý lỗi tải.

HR-VIRTUAL-AND-ATT-LEAVE-LATE-001 (`DEC-080`, `CHG-20261207-001`, `tp_organization 20.0.2.4.0`, `tp_hr_workspace 20.0.1.25.0`, `tp_hr_attendance 20.0.4.0.16`, `tp_request 20.0.2.6.0`):
- **Phòng ảo trong Nhân sự:** là phòng ban chính thức trên `hr.department` (`tp_department_kind`: `standard` / `virtual`), không tách model và không đếm trùng nhân sự; điều chuyển nhân viên đi qua wizard `tp.hr.role.wizard`; chặn non-HR/non-admin ghi cấu trúc phòng ban (`AccessError`).
- **Luồng duyệt một cấp đồng thời (ANY/OR) cho Đơn xin nghỉ phép (`HR_LEAVE`) & Đơn xin đi muộn (`HR_LATE_ARRIVAL`):** dùng chung một nguồn sự thật `tp.request`, quy tắc `direct_manager_and_system_admins` với `approval_policy='any_one'`. Khi gửi (`draft/returned → pending`), tập người nhận gồm **Quản lý trực tiếp** (`employee.parent_id`, dự phòng `department.manager_id`) + **toàn bộ Admin hệ thống** + **Admin tối cao** (loại trùng theo `user_id`, loại người gửi chống tự duyệt, loại trừ **Admin nghiệp vụ `admin_level='admin'`** trừ khi là QL trực tiếp). Chỉ cần **1 người** quyết định (`approve` / `reject` / `return`) dưới `FOR UPDATE NOWAIT` + `expected_version` + kiểm quyền sống là kết thúc ngay bước duyệt, tự động gỡ khỏi hàng đợi mọi peer và hiển thị rõ người đã duyệt; người gửi có thể thu hồi (`withdraw`), Admin hệ thống có thể vô hiệu lực sau duyệt (`invalidate`, bắt buộc lý do). Khi nhân viên điều chuyển phòng/đổi quản lý (`hr.employee`, `hr.version`, `hr.department`), mọi đơn `pending` tự động reconcile (`reroute`). Kỳ công đã chốt chặn nhân viên gửi & QL trực tiếp duyệt, chỉ cho Admin hệ thống xử lý bổ sung/vô hiệu lực với lý do bắt buộc và ghi `period_amend`. Tất cả các loại đề nghị khác (`HR_TRIP`, `FIN_ADVANCE`, ...) giữ nguyên workflow cũ không đổi. Xem [biên bản nghiệm thu](../demo/HR_VIRTUAL_AND_ATT_LEAVE_LATE_001_ACCEPTANCE.md).

ATT-REQUEST-HUB-001 (`DEC-082`, `CHG-20261207-004`, `tp_request 20.0.2.7.0`, `tp_hr_attendance 20.0.4.0.17`, `tp_branding 20.0.2.9.0`):
- Mở rộng quy tắc duyệt 1 cấp đồng thời (`direct_manager_and_system_admins` / `approval_policy='any_one'`, `allow_reject=True`) cho **toàn bộ 8 loại đơn chấm công** (`HR_LEAVE`, `HR_LATE_ARRIVAL`, `HR_EARLY_LEAVE`, `HR_ATT_SUPPLEMENT`, `ATT_CORRECTION`, `HR_BUSINESS_TRIP`, `HR_OVERTIME`, `HR_SHIFT_SWAP`) tập trung tại mục **Yêu cầu** trong Chấm công (`/app/cham-cong/yeu-cau`), giữ nguyên 100% quy trình các loại đề nghị ngoài Chấm công (`EQUIP_*`, `FIN_EXPENSE_ADVANCE`, `IT_SUPPORT`, `INTERNAL_GENERAL`).
- **Siết chặt bắt buộc Quản lý trực tiếp cho mọi cấp gửi đơn** (Nhân viên, Trưởng/phó phòng, Admin nghiệp vụ, Admin hệ thống, Admin tối cao): thiếu/tự trỏ/bị khóa/khác công ty Quản lý trực tiếp chỉ cho lưu Nháp, **chặn cứng gửi duyệt** ở backend (không tự bỏ qua quản lý sang Admin hệ thống). `HR_ATT_SUPPLEMENT` & `ATT_CORRECTION` đồng bộ nguyên tử 1-1 với `tp.hr.attendance.correction` (thêm `direct_manager_user_id` để Quản lý trực tiếp đọc/duyệt không cần quyền ghi bảng công rộng, đồng thời thu quyền Admin hệ thống chặn đọc ngay tức thì trên phiếu đang chờ duyệt). Xem [biên bản nghiệm thu](../demo/ATT_REQUEST_HUB_001_ACCEPTANCE.md).

Màn lịch/room/dialog/picker dùng transport XHR cục bộ trên bản ORM đã scoped: deadline 20 giây cho RPC không cache và chuyển native timeout thành error để core RPC settle (core chỉ nghe load/error). Không thay ORM guard, core/global RPC hoặc rule backend; request cache giữ nguyên transport/cache native, các RPC nghiệp vụ được kiểm ở đây không dùng cache. Timeout lúc ghi là kết quả chưa xác nhận: giữ form và operation token, không tự gửi lại; retry chỉ do người dùng và đối soát event thật. Không coi client timeout/abort là rollback backend.
