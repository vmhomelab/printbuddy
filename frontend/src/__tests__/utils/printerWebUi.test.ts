import { describe, it, expect } from 'vitest';
import { isLocalHost, printerWebUiUrl } from '../../utils/printerWebUi';

const p = (provider: string, api_url: string | null, ip_address = '', remote_web_ui_url: string | null = null) =>
  ({ provider, api_url, ip_address, remote_web_ui_url }) as Parameters<typeof printerWebUiUrl>[0];

describe('printerWebUiUrl', () => {
  it('uses the remote link only when Printbuddy is opened from outside the LAN', () => {
    const printer = p('fluidd', 'http://10.17.10.31:7125', '', 'https://fluidd.example.com');
    expect(printerWebUiUrl(printer, '192.168.1.20')).toBe('http://10.17.10.31');
    expect(printerWebUiUrl(printer, 'printbuddy.example.com')).toBe('https://fluidd.example.com');
    expect(printerWebUiUrl(p('fluidd', 'http://10.17.10.31:7125'), 'printbuddy.example.com')).toBe('http://10.17.10.31');
    expect(printerWebUiUrl(p('bambu', null, '10.0.0.9', 'https://x.example.com'), 'printbuddy.example.com')).toBeNull();
  });
  it.each([
    ['localhost', true], ['unraid', true], ['pb.local', true], ['10.1.2.3', true], ['172.20.0.1', true],
    ['192.168.0.9', true], ['[fd12::1]', true], ['172.32.0.1', false], ['8.8.8.8', false], ['pb.example.com', false],
  ])('isLocalHost(%s) = %s', (host, local) => expect(isLocalHost(host)).toBe(local));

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
