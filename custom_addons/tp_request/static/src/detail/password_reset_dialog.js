/** @odoo-module **/
import { Component, onWillDestroy, proxy, signal, useProps } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { registry } from "@web/core/registry";
import { useAutofocus, useService } from "@web/core/utils/hooks";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";

const UPPER = "ABCDEFGHJKLMNPQRSTUVWXYZ";
const LOWER = "abcdefghijkmnopqrstuvwxyz";
const DIGITS = "23456789";
const SYMBOLS = "@#$%&*!";
const ALL_CHARS = UPPER + LOWER + DIGITS + SYMBOLS;

function cryptoRandomInt(maxExclusive) {
    if (window.crypto && typeof window.crypto.getRandomValues === "function") {
        const buf = new Uint32Array(1);
        const limit = Math.floor(0x100000000 / maxExclusive) * maxExclusive;
        let val = 0;
        do {
            window.crypto.getRandomValues(buf);
            val = buf[0];
        } while (val >= limit);
        return val % maxExclusive;
    }
    return Math.floor(Math.random() * maxExclusive);
}

export function generateSafePassword(length = 12) {
    const size = Math.max(12, length || 12);
    const chars = [
        UPPER[cryptoRandomInt(UPPER.length)],
        UPPER[cryptoRandomInt(UPPER.length)],
        LOWER[cryptoRandomInt(LOWER.length)],
        LOWER[cryptoRandomInt(LOWER.length)],
        DIGITS[cryptoRandomInt(DIGITS.length)],
        DIGITS[cryptoRandomInt(DIGITS.length)],
        SYMBOLS[cryptoRandomInt(SYMBOLS.length)],
        SYMBOLS[cryptoRandomInt(SYMBOLS.length)],
    ];
    while (chars.length < size) {
        chars.push(ALL_CHARS[cryptoRandomInt(ALL_CHARS.length)]);
    }
    for (let i = chars.length - 1; i > 0; i--) {
        const j = cryptoRandomInt(i + 1);
        const tmp = chars[i];
        chars[i] = chars[j];
        chars[j] = tmp;
    }
    return chars.join("");
}

export function validateResetPasswordFields({ password, confirmation }, minLength = 8) {
    const min = Math.max(8, minLength || 8);
    const errors = [];
    const add = (id, label, message) => {
        if (message) {
            errors.push({ id, label, message, location: "Đặt lại mật khẩu" });
        }
    };
    if (!password || !password.trim()) {
        add("tp_req_reset_pw", "Mật khẩu mới", "Vui lòng nhập mật khẩu mới.");
    } else if (password !== password.trim()) {
        add("tp_req_reset_pw", "Mật khẩu mới", "Mật khẩu mới không được bắt đầu hoặc kết thúc bằng khoảng trắng.");
    } else if (password.length < min) {
        add("tp_req_reset_pw", "Mật khẩu mới", `Mật khẩu mới phải có tối thiểu ${min} ký tự.`);
    }
    if (!confirmation) {
        add("tp_req_reset_pw_confirm", "Nhập lại mật khẩu mới", "Vui lòng nhập lại mật khẩu mới.");
    } else if (password !== confirmation) {
        add("tp_req_reset_pw_confirm", "Nhập lại mật khẩu mới", "Hai lần nhập mật khẩu mới chưa khớp nhau.");
    }
    return errors;
}

export class TpRequestPasswordResetDialog extends Component {
    static template = "tp_request.PasswordResetDialog";
    static components = { Dialog, InlineErrors };
    props = useProps();

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.passwordInput = signal.ref();
        useAutofocus({ ref: this.passwordInput });
        this._copyTimer = null;
        this.state = proxy({
            password: "",
            confirmation: "",
            visible: false,
            copied: false,
            busy: false,
            attempted: false,
            attempt: 0,
            server: null,
        });
        onWillDestroy(() => {
            this.state.password = "";
            this.state.confirmation = "";
            if (this._copyTimer) {
                clearTimeout(this._copyTimer);
                this._copyTimer = null;
            }
        });
    }

    get minLength() {
        return Math.max(8, this.props.minLength || 8);
    }

    get errors() {
        return this.state.attempted ? validateResetPasswordFields(this.state, this.minLength) : [];
    }

    fieldError(id) {
        return this.errors.find((e) => e.id === id)?.message || "";
    }

    trimField(field) {
        if (typeof this.state[field] === "string") {
            const trimmed = this.state[field].trim();
            if (trimmed !== this.state[field]) {
                this.state[field] = trimmed;
            }
        }
    }

    generatePassword() {
        if (this.state.busy) return;
        const generated = generateSafePassword(Math.max(12, this.minLength));
        this.state.password = generated;
        this.state.confirmation = generated;
        this.state.visible = true;
        this.state.copied = false;
        this.state.server = null;
    }

    async copyPassword() {
        const val = this.state.password;
        if (!val) return;
        let ok = false;
        try {
            if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
                await navigator.clipboard.writeText(val);
                ok = true;
            }
        } catch {
            ok = false;
        }
        if (!ok) {
            try {
                const ta = document.createElement("textarea");
                ta.value = val;
                ta.setAttribute("readonly", "");
                ta.style.position = "fixed";
                ta.style.opacity = "0";
                document.body.appendChild(ta);
                ta.select();
                ok = document.execCommand("copy");
                document.body.removeChild(ta);
            } catch {
                ok = false;
            }
        }
        if (ok) {
            this.state.copied = true;
            if (this._copyTimer) {
                clearTimeout(this._copyTimer);
            }
            this._copyTimer = setTimeout(() => {
                this.state.copied = false;
                this._copyTimer = null;
            }, 2500);
        }
    }

    async submit(ev) {
        ev?.preventDefault();
        if (this.state.busy) return;
        this.trimField("password");
        this.trimField("confirmation");
        this.state.attempted = true;
        this.state.server = null;
        if (this.errors.length) {
            this.state.attempt += 1;
            return;
        }
        this.state.busy = true;
        try {
            await this.orm.call(
                "tp.request",
                "action_complete_password_reset",
                [[this.props.requestId]],
                {
                    new_password: this.state.password,
                    confirm_password: this.state.confirmation,
                    expected_version: this.props.version,
                }
            );
            this.state.password = "";
            this.state.confirmation = "";
            this.props.close();
            this.notification.add(
                `Đã đặt lại mật khẩu cho tài khoản ${this.props.targetLogin || ""} và hoàn tất phiếu ${this.props.requestCode || ""}.`,
                { type: "success" }
            );
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.props.requestId });
            this.env.bus.trigger("TP_REQUEST:REFRESH_COUNTS");
        } catch (error) {
            this.state.server = saveError(error, { verb: "đặt lại mật khẩu" });
            this.state.attempt += 1;
        } finally {
            this.state.busy = false;
        }
    }
}

registry.category("actions").add("tp_request.password_reset_dialog", async function (env, action) {
    try {
        await env.services.action.doAction({ type: "ir.actions.act_window_close" });
    } catch {
        // Ignore if no identitycheck modal was open
    }
    env.services.dialog.add(TpRequestPasswordResetDialog, action.params || {});
});

registry.category("actions").add("tp_request.password_reset_approved", async function (env, action) {
    const params = action.params || {};
    try {
        await env.services.action.doAction({ type: "ir.actions.act_window_close" });
    } catch {
        // Ignore if no identitycheck modal was open
    }
    env.services.notification.add(
        `Đã duyệt và đổi mật khẩu cho tài khoản ${params.targetLogin || ""} theo đề xuất (phiếu ${params.requestCode || ""}).`,
        { type: "success" }
    );
    env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: params.requestId });
    env.bus.trigger("TP_REQUEST:REFRESH_COUNTS");
});
