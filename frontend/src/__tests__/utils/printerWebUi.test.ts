import { describe, it, expect } from 'vitest';
import { printerWebUiUrl } from '../../utils/printerWebUi';

const p = (provider: string, api_url: string | null, ip_address = '') =>
  ({ provider, api_url, ip_address }) as Parameters<typeof printerWebUiUrl>[0];

describe('printerWebUiUrl', () => {
  it.each(['klipper', 'mainsail', 'fluidd'])('drops the Moonraker port for %s', (provider) => {
    expect(printerWebUiUrl(p(provider, 'http://10.17.10.31:7125'))).toBe('http://10.17.10.31');
  });
  it('keeps https and falls back to the IP address', () => {
    expect(printerWebUiUrl(p('fluidd', 'https://printer.lan:7125'))).toBe('https://printer.lan');
    expect(printerWebUiUrl(p('klipper', null, '10.0.0.5'))).toBe('http://10.0.0.5');
  });
  it('keeps the PrusaLink port and strips credentials', () => {
    expect(printerWebUiUrl(p('prusalink', 'http://user:pw@10.0.0.7:8080/api'))).toBe('http://10.0.0.7:8080');
    expect(printerWebUiUrl(p('prusaconnectlocal', 'http://10.0.0.8:8080'))).toBe('http://10.0.0.8:8080');
  });
  it('has no UI for other providers or unusable addresses', () => {
    expect(printerWebUiUrl(p('bambu', null, '10.0.0.9'))).toBeNull();
    expect(printerWebUiUrl(p('octoprint', 'http://10.0.0.9:5000'))).toBeNull();
    expect(printerWebUiUrl(p('klipper', 'javascript:alert(1)'))).toBeNull();
    expect(printerWebUiUrl(p('klipper', null, ''))).toBeNull();
  });
});
