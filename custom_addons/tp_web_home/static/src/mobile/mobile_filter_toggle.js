import { Component, proxy, useProps } from "@odoo/owl";
import { useService } from "@web/core/utils/hooks";

/**
 * MOBILE-UI-002: phone-only "Bộ lọc" button placed right before a filter block.
 * Above 767.98px it renders nothing, so the desktop DOM keeps the same elements.
 * Collapsing is CSS only (mobile_foundation.scss: `.tp-mfilter[aria-expanded="false"] + *`):
 * the filter block stays mounted and pending values are never lost.
 */
export class MobileFilterToggle extends Component {
    static template = "tp_web_home.MobileFilterToggle";
    props = useProps();

    setup() {
        this.ui = useService("ui");
        this.state = proxy({ open: false });
    }

    /** `values`: the filters behind the button; empty, false and "0" mean "not filtering". */
    get count() {
        return (this.props.values || []).filter((value) => value && value !== "0").length;
    }
}
