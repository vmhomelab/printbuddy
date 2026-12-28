/**
 * The rack AMS cards on PrintersPage: the H3C's AMS 3H (unit 32, nine slots,
 * trays 28-36) and the P3C's AMS 3P (unit 33, seven slots, trays 37-43, #90).
 *
 * The slot menu used to send `ams.id * 4 + slot` for every unit, which for a
 * rack AMS (32 * 4 = 128) lands in the AMS-HT range, so Load / Unload never
 * addressed the slot that was clicked.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { PrintersPage } from '../../pages/PrintersPage';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

const baseTray = {
  tray_color: 'FF0000FF',
  tray_type: 'PLA',
  tray_sub_brands: 'PLA Basic',
  tray_id_name: 'A00-R0',
  tray_info_idx: 'GFA00',
  remain: 80,
  k: 0.02,
  cali_idx: null,
  tag_uid: null,
  tray_uuid: null,
  nozzle_temp_min: 190,
  nozzle_temp_max: 230,
  drying_temp: null,
  drying_time: null,
  state: 11,
};

function printer(model: string) {
  return {
    id: 1,
    name: model,
    ip_address: '192.168.1.100',
    serial_number: '00M09A350100001',
    access_code: '12345678',
    model,
    enabled: true,
    nozzle_diameter: 0.4,
    nozzle_type: 'hardened_steel',
    location: 'Workshop',
    auto_archive: true,
    created_at: '2024-01-01T00:00:00Z',
    updated_at: '2024-01-01T00:00:00Z',
  };
}

function rackStatus(unitId: number, amsType: number, moduleType: string, slots: number) {
  return {
    connected: true,
    state: 'IDLE',
    progress: 0,
    layer_num: 0,
    total_layers: 0,
    temperatures: { nozzle: 25, bed: 25, chamber: 25 },
    remaining_time: 0,
    filename: null,
    wifi_signal: -50,
    speed_level: 2,
    vt_tray: [],
    ams: [
      {
        id: unitId,
        humidity: 30,
        temp: 25,
        is_ams_ht: false,
        serial_number: 'RACK00',
        sw_ver: '1.0.0',
        dry_time: 0,
        dry_status: 0,
        dry_sub_status: 0,
        dry_sf_reason: [],
        module_type: moduleType,
        ams_type: amsType,
        dry_zone_slots: [],
        tray: Array.from({ length: slots }, (_, id) => ({ id, ...baseTray })),
      },
    ],
  };
}

async function hoverSlot(slot: Element) {
  fireEvent.mouseEnter(slot);
  await waitFor(() => {
    expect(screen.getByText('Load')).toBeInTheDocument();
  });
}

describe('PrintersPage - rack AMS cards', () => {
  beforeEach(() => {
    server.use(http.get('/api/v1/queue/', () => HttpResponse.json([])));
  });

  it('draws the AMS 3P as one unit with seven slots', async () => {
    server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([printer('P3C')])),
      http.get('/api/v1/printers/:id/status', () => HttpResponse.json(rackStatus(33, 7, 'n11a', 7))),
    );

    render(<PrintersPage />);

    await waitFor(() => {
      expect(screen.getAllByTestId('filament-slot')).toHaveLength(7);
    });
    expect(screen.getByText('AMS 3P')).toBeInTheDocument();
  });

  it('Load on an AMS 3P slot sends Studio\'s tray id 37 + slot, not 33 * 4 + slot', async () => {
    const user = userEvent.setup();
    let loaded: string | null = null;

    server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([printer('P3C')])),
      http.get('/api/v1/printers/:id/status', () => HttpResponse.json(rackStatus(33, 7, 'n11a', 7))),
      http.post('/api/v1/printers/:id/ams/load', ({ request }) => {
        loaded = new URL(request.url).searchParams.get('tray_id');
        return HttpResponse.json({ success: true, message: 'Loading filament from AMS 3P slot 5' });
      }),
    );

    render(<PrintersPage />);

    await waitFor(() => {
      expect(screen.getAllByTestId('filament-slot')).toHaveLength(7);
    });

    // The fifth slot (index 4) is tray 37 + 4 = 41.
    await hoverSlot(screen.getAllByTestId('filament-slot')[4]);
    await user.click(screen.getByText('Load'));

    await waitFor(() => {
      expect(loaded).toBe('41');
    });
  });

  it('Unload on an AMS 3P slot names that slot', async () => {
    const user = userEvent.setup();
    let unloaded: string | null | undefined;

    server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([printer('P3C')])),
      http.get('/api/v1/printers/:id/status', () => HttpResponse.json(rackStatus(33, 7, 'n11a', 7))),
      http.post('/api/v1/printers/:id/ams/unload', ({ request }) => {
        unloaded = new URL(request.url).searchParams.get('tray_id');
        return HttpResponse.json({ success: true, message: 'Unloading filament' });
      }),
    );

    render(<PrintersPage />);

    await waitFor(() => {
      expect(screen.getAllByTestId('filament-slot')).toHaveLength(7);
    });

    await hoverSlot(screen.getAllByTestId('filament-slot')[6]);
    await user.click(screen.getByText('Unload'));

    await waitFor(() => {
      expect(unloaded).toBe('43');
    });
  });

  it('Load on an AMS 3H slot sends 28 + slot instead of the AMS-HT range', async () => {
    const user = userEvent.setup();
    let loaded: string | null = null;

    server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([printer('H3C')])),
      http.get('/api/v1/printers/:id/status', () => HttpResponse.json(rackStatus(32, 6, 'n10a', 9))),
      http.post('/api/v1/printers/:id/ams/load', ({ request }) => {
        loaded = new URL(request.url).searchParams.get('tray_id');
        return HttpResponse.json({ success: true, message: 'Loading filament from AMS 3H slot 3' });
      }),
    );

    render(<PrintersPage />);

    await waitFor(() => {
      expect(screen.getAllByTestId('filament-slot')).toHaveLength(9);
    });

    // The third slot (index 2) is tray 28 + 2 = 30 (32 * 4 + 2 = 130 was an AMS-HT id).
    await hoverSlot(screen.getAllByTestId('filament-slot')[2]);
    await user.click(screen.getByText('Load'));

    await waitFor(() => {
      expect(loaded).toBe('30');
    });
  });

  it('a regular AMS still sends ams.id * 4 + slot', async () => {
    const user = userEvent.setup();
    let loaded: string | null = null;

    server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([printer('X1C')])),
      http.get('/api/v1/printers/:id/status', () => HttpResponse.json(rackStatus(1, 1, 'ams', 4))),
      http.post('/api/v1/printers/:id/ams/load', ({ request }) => {
        loaded = new URL(request.url).searchParams.get('tray_id');
        return HttpResponse.json({ success: true, message: 'Loading filament from AMS 1 slot 3' });
      }),
    );

    render(<PrintersPage />);

    await waitFor(() => {
      expect(screen.getAllByTestId('filament-slot')).toHaveLength(4);
    });

    await hoverSlot(screen.getAllByTestId('filament-slot')[2]);
    await user.click(screen.getByText('Load'));

    await waitFor(() => {
      expect(loaded).toBe('6');
    });
  });
});
