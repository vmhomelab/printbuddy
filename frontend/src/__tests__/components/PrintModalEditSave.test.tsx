/**
 * Saving an edited queue item reports and closes once.
 *
 * The update mutation toasted, called onSuccess and closed the dialog on its
 * own, and the submit handler then did all three again: two "Queue item
 * updated" toasts, two closes, and on a failure two error toasts.
 */

import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { describe, it, expect, vi, beforeEach } from 'vitest';

import { render } from '../utils';
import { server } from '../mocks/server';

const mockShowToast = vi.fn();

vi.mock('../../contexts/ToastContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/ToastContext')>();
  return { ...actual, useToast: () => ({ showToast: mockShowToast }) };
});

import { PrintModal } from '../../components/PrintModal';

const queueItem = {
  id: 9, printer_id: 1, archive_id: 1, position: 1, scheduled_time: null, require_previous_success: false,
  auto_off_after: false, gcode_injection: false, manual_start: false, ams_mapping: null, plate_id: null,
  bed_levelling: true, flow_cali: false, vibration_cali: true, layer_inspect: false, timelapse: false,
  use_ams: true, status: 'pending', started_at: null, completed_at: null, error_message: null,
  created_at: '2024-01-01T00:00:00Z', archive_name: 'Edit Print', archive_thumbnail: null,
  printer_name: 'X1 Carbon', print_time_seconds: 3600, batch_id: null, batch_name: null,
};

function renderModal(onClose = vi.fn(), onSuccess = vi.fn()) {
  render(
    <PrintModal
      mode="edit-queue-item"
      archiveId={1}
      archiveName="Edit Print"
      queueItem={queueItem as never}
      onClose={onClose}
      onSuccess={onSuccess}
    />,
  );
  return { onClose, onSuccess };
}

describe('PrintModal edit-queue-item save', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    server.use(
      http.get('/api/v1/printers/', () =>
        HttpResponse.json([{ id: 1, name: 'X1 Carbon', model: 'X1C', ip_address: '192.168.1.100', enabled: true, is_active: true }]),
      ),
      http.get('/api/v1/printers/:id/status', () => HttpResponse.json({ connected: true, state: 'IDLE', ams: [], vt_tray: [] })),
      http.get('/api/v1/archives/:id', () => HttpResponse.json({ id: 1, sliced_for_model: null })),
      http.get('/api/v1/archives/:id/plates', () => HttpResponse.json({ is_multi_plate: false, plates: [] })),
      http.get('/api/v1/archives/:id/filament-requirements', () => HttpResponse.json({ filaments: [] })),
    );
  });

  it('toasts, reports success and closes once', async () => {
    server.use(http.patch('/api/v1/queue/:id', () => HttpResponse.json({ id: 9, status: 'pending' })));
    const user = userEvent.setup();
    const { onClose, onSuccess } = renderModal();

    await user.click(await screen.findByRole('button', { name: /save/i }));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    // Let anything still queued behind the first close run before counting.
    await new Promise((r) => setTimeout(r, 50));
    expect(mockShowToast).toHaveBeenCalledTimes(1);
    expect(onSuccess).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('shows one error toast on a failure and stays open', async () => {
    server.use(
      http.patch('/api/v1/queue/:id', () => HttpResponse.json({ detail: 'Queue item is printing' }, { status: 409 })),
    );
    const user = userEvent.setup();
    const { onClose } = renderModal();

    await user.click(await screen.findByRole('button', { name: /save/i }));

    await waitFor(() => expect(mockShowToast).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 50));
    expect(mockShowToast).toHaveBeenCalledTimes(1);
    expect(mockShowToast.mock.calls[0][1]).toBe('error');
    expect(onClose).not.toHaveBeenCalled();
  });

  /** ASAP and Queue differ only in the place in line, so ASAP has to move the item. */
  describe('ASAP', () => {
    type Row = { id: number; position: number };
    const NOT_MOVED = 'Saved, but the print could not be moved to the front of the queue';
    let line: Row[];
    let reorders: Row[][];
    /** Rows /reorder leaves out while still answering 200, as the backend does. */
    let skipped: number[];

    beforeEach(() => {
      line = [{ id: 7, position: 2 }, { id: 9, position: 3 }, { id: 5, position: 1 }];
      reorders = [];
      skipped = [];
      server.use(
        http.patch('/api/v1/queue/:id', () => HttpResponse.json({ id: 9, status: 'pending' })),
        http.get('/api/v1/queue/', () => HttpResponse.json(line.map((row) => ({ ...queueItem, ...row })))),
        http.post('/api/v1/queue/reorder', async ({ request }) => {
          const { items } = (await request.json()) as { items: Row[] };
          reorders.push(items);
          line = line.map((row) =>
            skipped.includes(row.id) ? row : { ...row, position: items.find((i) => i.id === row.id)!.position });
          return HttpResponse.json({ message: 'ok' });
        }),
      );
    });

    const save = async (pick?: 'ASAP') => {
      const user = userEvent.setup();
      const { onClose } = renderModal();
      if (pick) await user.click(await screen.findByRole('button', { name: pick }));
      await user.click(await screen.findByRole('button', { name: /save/i }));
      await waitFor(() => expect(onClose).toHaveBeenCalled());
    };

    it('moves a queued item to the front and keeps the order of the others', async () => {
      await save('ASAP');
      expect(reorders).toEqual([[{ id: 9, position: 1 }, { id: 5, position: 2 }, { id: 7, position: 3 }]]);
      expect(mockShowToast.mock.calls).toEqual([['Queue item updated']]);
    });

    it('does not reorder when Queue stays selected', async () => {
      await save();
      expect(reorders).toEqual([]);
      expect(mockShowToast.mock.calls).toEqual([['Queue item updated']]);
    });

    it('does not reorder an item that is already first', async () => {
      line = [{ id: 7, position: 6 }, { id: 9, position: 4 }];
      await save('ASAP');
      expect(reorders).toEqual([]);
      expect(mockShowToast.mock.calls).toEqual([['Queue item updated']]);
    });

    it('reports an error when the reorder is refused', async () => {
      server.use(http.post('/api/v1/queue/reorder', () => HttpResponse.json({ detail: 'no' }, { status: 403 })));
      await save('ASAP');
      expect(mockShowToast.mock.calls).toEqual([[NOT_MOVED, 'error']]);
    });

    it('reports an error when the reorder answers 200 but skipped the item', async () => {
      skipped = [9];
      await save('ASAP');
      expect(reorders).toHaveLength(1);
      expect(mockShowToast.mock.calls).toEqual([[NOT_MOVED, 'error']]);
    });

    it('reports an error when the item is no longer pending', async () => {
      line = [{ id: 7, position: 2 }, { id: 5, position: 1 }];
      await save('ASAP');
      expect(reorders).toEqual([]);
      expect(mockShowToast.mock.calls).toEqual([[NOT_MOVED, 'error']]);
    });

    it('does not move anything when the edit itself fails', async () => {
      server.use(http.patch('/api/v1/queue/:id', () => HttpResponse.json({ detail: 'printing' }, { status: 409 })));
      const user = userEvent.setup();
      const { onClose } = renderModal();
      await user.click(await screen.findByRole('button', { name: 'ASAP' }));
      await user.click(screen.getByRole('button', { name: /save/i }));
      await waitFor(() => expect(mockShowToast).toHaveBeenCalled());
      expect(reorders).toEqual([]);
      expect(onClose).not.toHaveBeenCalled();
    });
  });
});
