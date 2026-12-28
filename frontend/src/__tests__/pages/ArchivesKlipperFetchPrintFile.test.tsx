/**
 * Reprint of fileless Klipper archives (0 B) stays enabled while the G-code is
 * still on the printer, including the `.gcode.3mf` name QIDI printers use.
 *
 * The check only accepted `.gcode` / `.bgcode`, so a QIDI Max 4 archive named
 * `Frontblende_Servercase.gcode.3mf` kept the Print button greyed out
 * ("No 3MF file available") and the file was never fetched.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { screen } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { ArchivesPage } from '../../pages/ArchivesPage';
import { server } from '../mocks/server';

function archive(id: number, filename: string, printerId: number | null = 1) {
  return {
    id,
    filename,
    print_name: filename.split('.')[0],
    printer_id: printerId,
    printer_name: 'Qidi Max 4',
    file_path: '',
    file_size: 0,
    print_time_seconds: 6480,
    filament_used_grams: 59.1,
    status: 'completed',
    started_at: '2026-12-18T16:00:00Z',
    completed_at: '2026-12-18T17:48:00Z',
    thumbnail_path: null,
    notes: null,
    rating: null,
    project_id: null,
    project_name: null,
    project_color: null,
    print_count: 1,
    tags: '',
    created_at: '2026-12-18T16:00:00Z',
    updated_at: '2026-12-18T17:48:00Z',
    has_f3d: false,
  };
}

function mockServer(provider: string, archives: ReturnType<typeof archive>[]) {
  server.use(
    http.get('/api/v1/archives/', () => HttpResponse.json(archives)),
    http.get('/api/v1/archives/stats', () => HttpResponse.json({})),
    http.get('/api/v1/archives/tags', () => HttpResponse.json([])),
    http.get('/api/v1/archives/no-3mf-warning', () =>
      HttpResponse.json({ has_fallback: false, reason: null }),
    ),
    http.get('/api/v1/printers/', () =>
      HttpResponse.json([{ id: 1, name: 'Qidi Max 4', provider }]),
    ),
    http.get('/api/v1/projects/', () => HttpResponse.json([])),
  );
}

describe('ArchivesPage fileless Klipper archives', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('keeps Print enabled for a fileless .gcode.3mf archive on a Klipper printer', async () => {
    mockServer('klipper', [archive(1, 'Frontblende_Servercase.gcode.3mf')]);

    render(<ArchivesPage />);

    const buttons = await screen.findAllByTitle(/The G-code is fetched from the printer first/i);
    expect(buttons.length).toBeGreaterThan(0);
    for (const b of buttons) expect(b).not.toBeDisabled();
    expect(screen.queryByTitle(/No 3MF file available/i)).not.toBeInTheDocument();
  });

  it('still disables Print for a fileless .gcode.3mf archive on a non-Klipper printer', async () => {
    mockServer('bambu', [archive(1, 'Frontblende_Servercase.gcode.3mf')]);

    render(<ArchivesPage />);

    expect((await screen.findAllByTitle(/No 3MF file available/i)).length).toBeGreaterThan(0);
  });
});
