/**
 * Dispatch raw ZPL / CPCL / TSPL printer commands to an available Android/iOS PDA
 * Bluetooth WebView bridge when present, or return a graceful fallback result in
 * standard desktop/tablet browsers.
 */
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
