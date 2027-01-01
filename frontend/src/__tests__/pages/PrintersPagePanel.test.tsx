/**
 * The three keys on top of a printer card: what they show, and that a press
 * asks first and then reaches the plug or the plate gate of that printer.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { cleanup, screen, waitFor, fireEvent } from '@testing-library/react';
import { render } from '../utils';
import { PrintersPage } from '../../pages/PrintersPage';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

const printer = {
  id: 1, name: 'X1C', ip_address: '192.168.1.100', serial_number: '01P00A000000001', access_code: '12345678',
  model: 'X1C', enabled: true, nozzle_diameter: 0.4, nozzle_type: 'stainless_steel', location: null,
  auto_archive: true, created_at: '2024-01-01T00:00:00Z', updated_at: '2024-01-01T00:00:00Z',
};
const plug = { id: 7, name: 'X1C plug', printer_id: 1, plug_type: 'homeassistant', enabled: true, auto_off: false, auto_off_executed: false };

/** The first render of the page can take longer than the default second. */
const PAGE_WAIT = { timeout: 5000 };

let sent: string[];

function serve({ status = {}, lastPrint, plugState, keys = true }: { status?: object; lastPrint?: object; plugState?: 'ON' | 'OFF'; keys?: boolean }) {
  let awaiting = (status as { awaiting_plate_clear?: boolean }).awaiting_plate_clear ?? false;
  server.use(
    http.get('/api/v1/printers/', () => HttpResponse.json([printer])),
    http.get('/api/v1/printers/:id/status', () =>
      HttpResponse.json({ connected: true, state: 'IDLE', hms_errors: [], ams: [], vt_tray: [], temperatures: {}, ...status, awaiting_plate_clear: awaiting })),
    http.get('/api/v1/archives/last-per-printer', () =>
      HttpResponse.json(lastPrint ? [{ id: 9, printer_id: 1, print_name: 'part', ...lastPrint }] : [])),
    http.get('/api/v1/settings/', () => HttpResponse.json({ require_plate_clear: true })),
    http.get('/api/v1/settings/ui-preferences', () =>
      HttpResponse.json({ require_plate_clear: true, ...(keys ? { printer_status_keys: true } : {}) })),
    http.get('/api/v1/smart-plugs/by-printer/:id', () => HttpResponse.json(plugState ? plug : null)),
    http.get('/api/v1/smart-plugs/:id/status', () => HttpResponse.json({ state: plugState, reachable: true })),
    http.post('/api/v1/smart-plugs/:id/control', async ({ params, request }) => {
      sent.push(`plug ${params.id} ${((await request.json()) as { action: string }).action}`);
      return HttpResponse.json({ success: true });
    }),
    http.post('/api/v1/printers/:id/clear-plate', ({ params }) => {
      sent.push(`plate ${params.id}`);
      awaiting = false;
      return HttpResponse.json({ success: true, message: '' });
    }),
  );
  render(<PrintersPage />);
}

const key = (name: string) => document.querySelector<HTMLElement>(`#printer-card-1 [data-panel="${name}"]`)!;
const shows = (power: string, plate: string, print: string | undefined) =>
  waitFor(() => expect([key('power').dataset.value, key('plate').dataset.value, key('print').dataset.value]).toEqual([power, plate, print]), PAGE_WAIT);
/** The dialog is drawn after the card, so its button is the last one with that text. */
const confirm = (text: RegExp) => fireEvent.click(screen.getAllByText(text, { selector: 'button, button *' }).at(-1)!);

describe('printer card panel', () => {
  // The shared mock of localStorage remembers nothing.
  const cardSize = (size: string | null) =>
    vi.mocked(localStorage.getItem).mockImplementation((name) => (name === 'printerCardSize' ? size : null));
  beforeEach(() => { sent = []; cardSize(null); });

  it.each(['1', '2'])('leaves the card as it was while the setting is off (card size %s)', async (size) => {
    cardSize(size);
    serve({ status: { state: 'FINISH', awaiting_plate_clear: true }, plugState: 'ON', keys: false });
    const clearPlate = await screen.findByRole('button', { name: 'Mark plate as cleared' }, PAGE_WAIT);
    expect(screen.queryByTestId('printer-panel')).not.toBeInTheDocument();
    expect(document.querySelector('[data-panel]')).toBeNull();
    // The small card keeps its connection dot and its plate button, which does not ask.
    if (size === '1') expect(screen.getByTitle('Connected')).toBeInTheDocument();
    else expect(screen.queryByTitle('Connected')).not.toBeInTheDocument();
    fireEvent.click(clearPlate);
    await waitFor(() => expect(sent).toEqual(['plate 1']));
  });

  it('is yellow for a pause without a known reason and red for one with an error', async () => {
    serve({ status: { state: 'PAUSE' } });
    await shows('on', 'inUse', 'paused');
    expect(key('print').className).toMatch(/yellow.*blink/);
    cleanup();
    serve({ status: { state: 'PAUSE', hms_errors: [{ code: '0x8011', attr: 0x07008011, module: 7, severity: 2, description: 'AMS slot 1 ran out of filament.' }] } });
    await shows('on', 'inUse', 'fault');
    expect(key('print').className).toMatch(/error.*blink/);
  });

  it('shows a running print', async () => {
    serve({ status: { state: 'RUNNING' } });
    await shows('on', 'inUse', 'printing');
    expect(key('plate').tagName).not.toBe('BUTTON');
  });

  it('shows a printer that is off with its plate still to clear', async () => {
    serve({ status: { connected: false, state: null, awaiting_plate_clear: true }, lastPrint: { status: 'completed' }, plugState: 'OFF' });
    await shows('off', 'waiting', 'finished');
  });

  it('is only a light without a plug', async () => {
    serve({});
    await shows('on', 'free', 'ready');
    expect(key('power').tagName).not.toBe('BUTTON');
  });

  it('switches the printer on after asking', async () => {
    serve({ status: { connected: false, state: null }, plugState: 'OFF' });
    await shows('off', 'free', undefined);
    await waitFor(() => expect(key('power').tagName).toBe('BUTTON'));
    fireEvent.click(key('power'));
    expect(sent).toEqual([]);
    confirm(/power on/i);
    await waitFor(() => expect(sent).toEqual(['plug 7 on']));
  });

  it('switches an idle printer off after asking', async () => {
    serve({ plugState: 'ON' });
    await waitFor(() => expect(key('power').tagName).toBe('BUTTON'));
    fireEvent.click(key('power'));
    expect(screen.getByText(/are you sure you want to turn off/i)).toBeInTheDocument();
    expect(sent).toEqual([]);
    confirm(/power off/i);
    await waitFor(() => expect(sent).toEqual(['plug 7 off']));
  });

  it.each(['RUNNING', 'PAUSE', 'PREPARE'])('does not switch off during a print (%s)', async (state) => {
    serve({ status: { state }, plugState: 'ON' });
    await waitFor(() => expect(key('power').tagName).toBe('BUTTON'));
    expect(key('power')).toBeDisabled();
    fireEvent.click(key('power'));
    expect(screen.queryByText(/are you sure you want to turn off/i)).not.toBeInTheDocument();
  });

  it('warns before cutting a printer it cannot see', async () => {
    serve({ status: { connected: false, state: null }, plugState: 'ON' });
    await shows('unseen', 'free', undefined);
    fireEvent.click(key('power'));
    expect(screen.getByText(/check that it is not printing/i)).toBeInTheDocument();
  });

  it.each(['1', '2'])('confirms the plate after asking (card size %s)', async (size) => {
    cardSize(size);
    serve({ status: { state: 'FINISH', awaiting_plate_clear: true }, lastPrint: { status: 'completed' } });
    await shows('on', 'waiting', 'finished');
    // Icons only on the small card, where the keys take the place of the dot.
    expect(key('plate').textContent).toBe(size === '1' ? '' : 'To clear');
    expect(screen.queryByTitle('Connected')).not.toBeInTheDocument();
    fireEvent.click(key('plate'));
    expect(screen.getByText(/if a print is queued, it can start right away/i)).toBeInTheDocument();
    expect(sent).toEqual([]);
    confirm(/^confirm$/i);
    await waitFor(() => expect(sent).toEqual(['plate 1']));
    await shows('on', 'free', 'ready');
  });
});
