import type { Printer } from '../api/client';

/** True when the browser reaches Printbuddy over the LAN (private/loopback IP, single-label or .local-style host). */
export function isLocalHost(hostname: string): boolean {
  const h = hostname.toLowerCase().replace(/^\[|\]$/g, '');
  if (!h.includes('.') && !h.includes(':')) return true;
  if (/\.(local|lan|home|internal|home\.arpa)$/.test(h)) return true;
  if (h === '::1' || /^f[cd][0-9a-f]{2}:/.test(h) || /^fe80:/.test(h)) return true;
  const m = /^(\d+)\.(\d+)\.\d+\.\d+$/.exec(h);
  if (!m) return false;
  const [a, b] = [Number(m[1]), Number(m[2])];
  return a === 10 || a === 127 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168) || (a === 169 && b === 254);
}

/**
 * Address of a printer's own web interface (Fluidd / Mainsail / PrusaLink), or
 * null when the provider has none we can derive.
 *
 * Moonraker's `api_url` points at the API port (7125); Fluidd and Mainsail are
 * served by the reverse proxy on the host's default port, so the port is
 * dropped. PrusaLink and Prusa Connect Local serve their UI on the API address.
 * Only the origin is used, so credentials embedded in `api_url` never leak into
 * a link.
 *
 * When Printbuddy itself is opened from outside the LAN, the printer's
 * configured `remote_web_ui_url` is used instead, since the LAN address would
 * not resolve there; without one the LAN address is still offered.
 */
export function printerWebUiUrl(
  printer: Pick<Printer, 'provider' | 'api_url' | 'ip_address' | 'remote_web_ui_url'>,
  pageHostname: string = window.location.hostname,
): string | null {
  const isMoonraker = printer.provider === 'klipper' || printer.provider === 'mainsail' || printer.provider === 'fluidd';
  if (!isMoonraker && printer.provider !== 'prusalink' && printer.provider !== 'prusaconnectlocal') return null;

  if (printer.remote_web_ui_url && !isLocalHost(pageHostname)) return printer.remote_web_ui_url;

  const source = printer.api_url?.trim() || (printer.ip_address?.trim() ? `http://${printer.ip_address.trim()}` : '');
  if (!source) return null;
  try {
    const url = new URL(/^https?:\/\//i.test(source) ? source : `http://${source}`);
    if (isMoonraker) url.port = '';
    return url.origin;
  } catch {
    return null;
  }
}
