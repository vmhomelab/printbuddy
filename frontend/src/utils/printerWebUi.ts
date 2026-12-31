import type { Printer } from '../api/client';

/**
 * Address of a printer's own web interface (Fluidd / Mainsail / PrusaLink), or
 * null when the provider has none we can derive.
 *
 * Moonraker's `api_url` points at the API port (7125); Fluidd and Mainsail are
 * served by the reverse proxy on the host's default port, so the port is
 * dropped. PrusaLink and Prusa Connect Local serve their UI on the API address.
 * Only the origin is used, so credentials embedded in `api_url` never leak into
 * a link.
 */
export function printerWebUiUrl(
  printer: Pick<Printer, 'provider' | 'api_url' | 'ip_address'>,
): string | null {
  const isMoonraker = printer.provider === 'klipper' || printer.provider === 'mainsail' || printer.provider === 'fluidd';
  if (!isMoonraker && printer.provider !== 'prusalink' && printer.provider !== 'prusaconnectlocal') return null;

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
