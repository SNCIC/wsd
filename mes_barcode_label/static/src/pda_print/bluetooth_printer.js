/** @odoo-module **/

import { _t } from "@web/core/l10n/translation";

// PDA Bluetooth label printer transport (mes_barcode_label quick print).
//
// Transport priority:
//   1. window.AndroidPrint — the Android WebView host app bridge (the PDA
//      manufacturer's shell injects it; the shell owns the Bluetooth bond).
//   2. Web Bluetooth API (navigator.bluetooth) — direct GATT connection to
//      portable CPCL/TSPL label printers.
//   3. Preview fallback — no device paired: the screen renders the raw
//      command and offers copy-to-clipboard so the operator can still
//      verify / hand the payload to a desktop channel (test/preview).
//
// The last successfully paired printer name is remembered in localStorage so
// the persistent status bar can show it across sessions.

const PRINTER_NAME_KEY = "mes_barcode_label.pda_printer_name";

// BLE services commonly exposed by portable label printers (HPRT / NIIMBOT /
// HM-10 style serial bridges…). requestDevice() with acceptAllDevices needs
// them listed as optionalServices to be reachable afterwards.
const OPTIONAL_PRINTER_SERVICES = [
    "000018f0-0000-1000-8000-00805f9b34fb", // Printer service
    "0000fff0-0000-1000-8000-00805f9b34fb", // HM-10 style serial bridge
    "0000ffe0-0000-1000-8000-00805f9b34fb", // JDY / serial bridge
    "0000ff00-0000-1000-8000-00805f9b34fb",
    "0000af30-0000-1000-8000-00805f9b34fb", // Brother
    "0000ae30-0000-1000-8000-00805f9b34fb", // Citizen / Epson style
];

// Safe BLE write chunk: 23-byte ATT MTU minus the 3-byte opcode header.
const BLE_CHUNK_SIZE = 20;

export class PdaBluetoothPrinter {
    constructor() {
        this.device = null;
        this.characteristic = null;
        this.transport = "none"; // 'android' | 'webbluetooth' | 'none'
        this.status = "idle"; // 'idle' | 'connecting' | 'connected' | 'error'
        this.lastError = "";
        this.printerName = "";
        this.listeners = new Set();
        this._boundOnDisconnected = this._onGattDisconnected.bind(this);
    }

    // ------------------------------------------------------------------
    // Plumbing
    // ------------------------------------------------------------------
    get androidBridge() {
        return typeof window !== "undefined" ? window.AndroidPrint : undefined;
    }

    get webBluetoothSupported() {
        return typeof navigator !== "undefined" && !!navigator.bluetooth;
    }

    get canPair() {
        return !!this.androidBridge || this.webBluetoothSupported;
    }

    get isConnected() {
        if (this.transport === "android") {
            const bridge = this.androidBridge;
            if (typeof bridge.isConnected === "function") {
                try {
                    return !!bridge.isConnected();
                } catch {
                    return true;
                }
            }
            return true;
        }
        if (this.transport === "webbluetooth") {
            return !!(this.device?.gatt?.connected && this.characteristic);
        }
        return false;
    }

    onStatusChange(callback) {
        this.listeners.add(callback);
        return () => this.listeners.delete(callback);
    }

    _notify() {
        for (const callback of this.listeners) {
            try {
                callback(this);
            } catch {
                // listener errors never break printing
            }
        }
    }

    // ------------------------------------------------------------------
    // Remembered printer name (localStorage)
    // ------------------------------------------------------------------
    loadRememberedName() {
        try {
            return window.localStorage.getItem(PRINTER_NAME_KEY) || "";
        } catch {
            return "";
        }
    }

    _rememberName(name) {
        this.printerName = name || "";
        try {
            if (this.printerName) {
                window.localStorage.setItem(PRINTER_NAME_KEY, this.printerName);
            } else {
                window.localStorage.removeItem(PRINTER_NAME_KEY);
            }
        } catch {
            // private-mode browsers: memory-only fallback
        }
    }

    forgetPrinter() {
        this._rememberName("");
        this.transport = "none";
        this.status = "idle";
        this._safeDisconnect();
        this._notify();
    }

    // ------------------------------------------------------------------
    // Pairing
    // ------------------------------------------------------------------
    async connect() {
        if (this.androidBridge) {
            return this._connectAndroid();
        }
        if (this.webBluetoothSupported) {
            return this._connectWebBluetooth();
        }
        this.status = "error";
        this.lastError = _t(
            "No Bluetooth transport is available on this device. The screen stays in preview mode."
        );
        this._notify();
        return false;
    }

    async _connectAndroid() {
        const bridge = this.androidBridge;
        this.status = "connecting";
        this._notify();
        try {
            if (typeof bridge.connect === "function") {
                const remembered = this.loadRememberedName();
                const result = await bridge.connect(remembered || undefined);
                if (result === false) {
                    throw new Error(_t("The Android print bridge refused the connection."));
                }
            }
            if (typeof bridge.isConnected === "function" && !bridge.isConnected()) {
                throw new Error(_t("The Android print bridge is not connected."));
            }
            let name = this.loadRememberedName();
            if (typeof bridge.getPrinterName === "function") {
                name = bridge.getPrinterName() || name;
            } else if (typeof bridge.printerName === "function") {
                name = bridge.printerName() || name;
            } else if (typeof bridge.name === "string") {
                name = bridge.name || name;
            }
            this._rememberName(name || _t("Android printer"));
            this.transport = "android";
            this.status = "connected";
            this.lastError = "";
            this._notify();
            return true;
        } catch (error) {
            this.transport = "none";
            this.status = "error";
            this.lastError = error?.message || _t("Android printer connection failed.");
            this._notify();
            return false;
        }
    }

    async _connectWebBluetooth() {
        this.status = "connecting";
        this._notify();
        try {
            this._safeDisconnect();
            const device = await navigator.bluetooth.requestDevice({
                // Printers advertise different services; let the operator pick
                // any bonded device, then look for a writable characteristic
                // among the well-known printer services.
                acceptAllDevices: true,
                optionalServices: OPTIONAL_PRINTER_SERVICES,
            });
            this.device = device;
            device.addEventListener("gattserverdisconnected", this._boundOnDisconnected);
            const server = await device.gatt.connect();
            const characteristic = await this._findWritableCharacteristic(server);
            this.characteristic = characteristic;
            this._rememberName(device.name || device.id.slice(0, 12));
            this.transport = "webbluetooth";
            this.status = "connected";
            this.lastError = "";
            this._notify();
            return true;
        } catch (error) {
            this._safeDisconnect();
            this.transport = "none";
            if (error?.name === "NotFoundError") {
                // operator cancelled the chooser: back to idle, not an error
                this.status = "idle";
                this.lastError = "";
            } else {
                this.status = "error";
                this.lastError =
                    error?.message ||
                    _t("Bluetooth pairing failed; no writable printer characteristic was found.");
            }
            this._notify();
            return false;
        }
    }

    async _findWritableCharacteristic(server) {
        for (const serviceUuid of OPTIONAL_PRINTER_SERVICES) {
            let service;
            try {
                service = await server.getPrimaryService(serviceUuid);
            } catch {
                continue; // this printer does not expose that service
            }
            const characteristics = await service.getCharacteristics();
            const writable = characteristics.find(
                (characteristic) =>
                    characteristic.properties.write ||
                    characteristic.properties.writeWithoutResponse
            );
            if (writable) {
                return writable;
            }
        }
        throw new Error(
            _t("No writable characteristic found on the selected Bluetooth printer.")
        );
    }

    _onGattDisconnected() {
        if (this.transport === "webbluetooth") {
            this.characteristic = null;
            this.status = "idle";
            this._notify();
        }
    }

    _safeDisconnect() {
        if (this.device?.gatt?.connected) {
            try {
                this.device.gatt.disconnect();
            } catch {
                // already gone
            }
        }
        if (this.device) {
            this.device.removeEventListener?.("gattserverdisconnected", this._boundOnDisconnected);
        }
        this.device = null;
        this.characteristic = null;
    }

    async disconnect() {
        this._safeDisconnect();
        this.transport = "none";
        this.status = "idle";
        this._notify();
    }

    // ------------------------------------------------------------------
    // Printing
    // ------------------------------------------------------------------
    async print(rawCommand, copies = 1) {
        if (this.transport === "android") {
            return this._printAndroid(rawCommand, copies);
        }
        if (this.transport === "webbluetooth" && this.isConnected) {
            return this._printWebBluetooth(rawCommand);
        }
        throw new Error(
            _t("No Bluetooth printer is connected; pair a printer from the status bar first.")
        );
    }

    _printAndroid(rawCommand, copies) {
        const bridge = this.androidBridge;
        const payload = btoa(unescape(encodeURIComponent(rawCommand)));
        try {
            if (typeof bridge.printBase64 === "function") {
                bridge.printBase64(payload, copies);
                return true;
            }
            if (typeof bridge.print === "function") {
                bridge.print(rawCommand, copies);
                return true;
            }
            if (typeof bridge.printText === "function") {
                bridge.printText(rawCommand, copies);
                return true;
            }
            throw new Error(
                _t("The Android print bridge does not expose a print method.")
            );
        } catch (error) {
            if (error?.message) {
                throw error;
            }
            throw new Error(_t("The Android print bridge failed to send the job."));
        }
    }

    async _printWebBluetooth(rawCommand) {
        const data = new TextEncoder().encode(rawCommand);
        const characteristic = this.characteristic;
        const useResponse = !!characteristic.properties.write;
        for (let offset = 0; offset < data.length; offset += BLE_CHUNK_SIZE) {
            const chunk = data.slice(offset, offset + BLE_CHUNK_SIZE);
            // writeValue honors write-with-response, writeValueWithoutResponse
            // the fire-and-forget variant used by most portable printers.
            if (useResponse) {
                await characteristic.writeValue(chunk);
            } else {
                await characteristic.writeValueWithoutResponse(chunk);
            }
        }
        return true;
    }
}
