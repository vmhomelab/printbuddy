/** The label that says when each queued print starts, on its row and on its group. */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { QueuePage } from '../../pages/QueuePage';

const base = {
  printer_id: 1, printer_name: 'X1 Carbon', archive_id: null, library_file_id: null, status: 'pending', scheduled_time: null,
  require_previous_success: false, auto_off_after: false, manual_start: false, ams_mapping: null, plate_id: null,
  use_ams: true, started_at: null, completed_at: null, error_message: null, created_at: '2024-01-01T00:00:00Z',
  archive_thumbnail: null, print_time_seconds: null, batch_id: null, batch_name: null,
};
const inDays = (days: number, hour: number) => {
  const d = new Date();
  d.setDate(d.getDate() + days);
  d.setHours(hour, 0, 0, 0);
  return d.toISOString();
};

async function show(items: object[]) {
  server.use(
    http.get('/api/v1/queue/', () => HttpResponse.json(items.map((i, n) => ({ ...base, id: n + 1, position: n + 1, archive_name: `Part ${n + 1}`, ...i })))),
    http.get('/api/v1/settings/', () => HttpResponse.json({ time_format: '24h' })),
    http.get('/api/v1/settings/ui-preferences', () => HttpResponse.json({ time_format: '24h' })),
  );
  render(<QueuePage />);
  await waitFor(() => expect(screen.getAllByTestId('queue-start').length).toBeGreaterThan(0));
}
const labels = () => screen.getAllByTestId('queue-start').map((e) => [e.dataset.start, e.textContent]);

describe('queue start label', () => {
  // The shared mock answers undefined, which the page reads as "last one first".
  beforeEach(() => { vi.mocked(localStorage.getItem).mockReturnValue(null); });

  it('says ASAP, Queue, Scheduled or Manual start', async () => {
    await show([{}, {}, { scheduled_time: inDays(1, 8) }, { manual_start: true }]);
    await waitFor(() => expect(labels()).toEqual([
      ['now', 'ASAPwhen free'],
      ['queued', 'Queue#2'],
      ['scheduled', 'ScheduledTomorrow08:00'],
      ['manual', 'Manual startpress ▶'],
    ]));
  });

  it('shows the day of a later start, and the planned time of a manual one apart', async () => {
    await show([{ scheduled_time: inDays(3, 9) }, { manual_start: true, scheduled_time: inDays(1, 8) }]);
    await waitFor(() => expect(labels()[0][1]).toMatch(/^Scheduled.*\d.*09:00$/));
    expect(labels()[0][1]).not.toMatch(/today|tomorrow/i);
    expect(labels()[1]).toEqual(['manual', 'Manual startpress ▶Tomorrow 08:00']);
  });

  it('marks a start that has passed as late', async () => {
    await show([{ scheduled_time: new Date(Date.now() - 3_600_000).toISOString() }]);
    expect(labels()[0][0]).toBe('late');
  });

  it('shows the first start of a collapsed group', async () => {
    await show([{}, { batch_id: 3, batch_name: 'Set' }, { batch_id: 3, batch_name: 'Set' }]);
    await waitFor(() => expect(labels().map((l) => l[1])).toEqual(['ASAPwhen free', 'Queue#2']));
  });

  it('counts a job for any printer of a model in the same line', async () => {
    server.use(http.get('/api/v1/printers/', () =>
      HttpResponse.json([{ id: 1, name: 'X1 Carbon', model: 'X1C', location: null, ip_address: '192.168.1.100', enabled: true, is_active: true }])));
    await show([{ printer_id: null, target_model: 'X1C' }, {}]);
    await waitFor(() => expect(labels().map((l) => l[1])).toEqual(['ASAPwhen free', 'Queue#2']));
  });

  it('says when a print has no printer to start on', async () => {
    await show([{ printer_id: null, target_model: null }]);
    expect(labels()).toEqual([['unassigned', 'Unassigned']]);
  });

  it('puts the print that is being sent to the printer first', async () => {
    await show([{}, { dispatching: true }]);
    await waitFor(() => expect(labels().map((l) => l[0])).toEqual(['queued', 'now']));
  });

  it('has no label on a running print', async () => {
    await show([{ status: 'printing', started_at: '2024-01-01T00:00:00Z' }, {}]);
    expect(labels()).toHaveLength(1);
  });
});
