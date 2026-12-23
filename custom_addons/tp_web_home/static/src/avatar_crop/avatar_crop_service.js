import { registry } from "@web/core/registry";
import { AvatarCropDialog } from "./avatar_crop_dialog";

export const tpAvatarCropService = {
    dependencies: ["dialog"],
    start(_env, { dialog }) {
        return {
            /**
             * Open the unified TPD avatar crop & alignment dialog.
             * @param {Object} opts
             * @param {File|Blob|{data:string,type?:string,name?:string}} opts.source
             * @param {(croppedB64: string, meta: Object) => Promise<any>|any} opts.onSave
             * @param {() => void} [opts.onCancel]
             */
            open({ source, onSave, onCancel } = {}) {
                return dialog.add(AvatarCropDialog, {
                    source,
                    onSave,
                    onCancel,
                });
            },
        };
    },
};

registry.category("services").add("tp_avatar_crop", tpAvatarCropService);
