/**
 * Bluetooth label dispatch for the PDA workshop apps.
 *
 * Two channels, in order of preference:
 *
 * 1. Vendor PrintServer APP scheme (K300 / K329 printers): the server
 *    renders CPCL-JSON command dicts, the browser base64-encodes them into
 *    the ``printserver:cpcl?content=`` URL scheme, and the installed
 *    PrintServer APP picks the job up and prints over Bluetooth. Same
 *    contract as the vendor web print demo pages and sn_wsd_label.
 *
 * 2. Raw ZPL / CPCL / TSPL dispatch through an Android/iOS PDA WebView
 *    Bluetooth bridge (window.MesBluetoothPrinter and friends) or a
 *    graceful fallback result in standard desktop/tablet browsers.
 */

/** Base64-encode a UTF-8 string without corrupting multi-byte chars. */
function utf8ToBase64(text) {
    const bytes = new TextEncoder().encode(text);
    let binary = "";
    for (const byte of bytes) {
        binary += String.fromCharCode(byte);
    }
    return btoa(binary);
}

/**
 * Send vendor CPCL-JSON commands to the PrintServer APP.
 *
 * @param {Array<Object>} commands JSON command dicts (INIT / PAGE-WIDTH /
 *   TEXT / BARCODE / BITMAP / PRINT).
 * @returns {{ dispatched: boolean, error?: string }} dispatch result; a
 *   scheme navigation is fire-and-forget, the APP acknowledges printing
 *   itself.
 */
export function sendCommandsToPrintServer(commands) {
    if (!Array.isArray(commands) || !commands.length) {
        return { dispatched: false, error: "empty_commands" };
    }
    try {
        const payload = utf8ToBase64(JSON.stringify(commands));
        window.location.href = "printserver:cpcl?content=" + payload;
        return { dispatched: true };
    } catch (err) {
        return { dispatched: false, error: err?.message || String(err) };
    }
}

export async function sendRawToBluetoothPrinter(rawCommand, engine = "cpcl") {
    if (!rawCommand) {
        return { bridged: false, bridgeName: "", detail: "empty_command" };
    }
    try {
        if (window.MesBluetoothPrinter && typeof window.MesBluetoothPrinter.printRaw === "function") {
            await Promise.resolve(window.MesBluetoothPrinter.printRaw(rawCommand, engine));
            return { bridged: true, bridgeName: "MesBluetoothPrinter" };
        }
        if (window.AndroidPrinter && typeof window.AndroidPrinter.printRaw === "function") {
            await Promise.resolve(window.AndroidPrinter.printRaw(rawCommand));
            return { bridged: true, bridgeName: "AndroidPrinter" };
        }
        if (window.BluetoothPrinter && typeof window.BluetoothPrinter.print === "function") {
            await Promise.resolve(window.BluetoothPrinter.print(rawCommand));
            return { bridged: true, bridgeName: "BluetoothPrinter" };
        }
        if (window.webkit?.messageHandlers?.mesBluetoothPrint?.postMessage) {
            window.webkit.messageHandlers.mesBluetoothPrint.postMessage({
                engine,
                rawCommand,
            });
            return { bridged: true, bridgeName: "webkit.mesBluetoothPrint" };
        }
    } catch (err) {
        return {
            bridged: false,
            bridgeName: "error",
            error: err?.message || String(err),
        };
    }
    return { bridged: false, bridgeName: "" };
}

/**
 * Preferred dispatch: vendor PrintServer CPCL-JSON scheme when the server
 * provides commands, else the legacy WebView raw bridge.
 *
 * @returns the PrintServer result ({ dispatched, error? }) when the scheme
 *   channel was used, otherwise the legacy bridge result ({ bridged, ... }).
 */
export async function dispatchBluetoothLabel(printResult) {
    if (Array.isArray(printResult?.cpcl_json_commands) && printResult.cpcl_json_commands.length) {
        return sendCommandsToPrintServer(printResult.cpcl_json_commands);
    }
    return sendRawToBluetoothPrinter(printResult?.raw_command, printResult?.engine);
}
