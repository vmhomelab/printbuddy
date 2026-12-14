/**
 * PRINTBUDDY_EXTERNAL_URL pins the External URL (#92): the field shows the
 * environment value read-only and the page never writes the browser origin
 * over it.
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { SettingsPage } from '../../pages/SettingsPage';
import { setAuthToken } from '../../api/client';

const settings = {
  auto_archive: true,
  save_thumbnails: true,
  capture_finish_photo: true,
  default_filament_cost: 25.0,
  currency: 'USD',
  time_format: 'system',
  date_format: 'system',
  mqtt_enabled: false,
  ha_enabled: false,
  ha_url: '',
  ha_token: '',
  check_updates: false,
  check_printer_firmware: false,
  external_url: 'https://print.example.com',
  external_url_from_env: true,
};

describe('SettingsPage External URL from environment', () => {
  let saves: Record<string, unknown>[];

  beforeEach(() => {
    window.history.replaceState({}, '', '/');
    vi.mocked(localStorage.getItem).mockReset();
    localStorage.clear();
    setAuthToken(null);
    saves = [];
    server.use(
      http.get('/api/v1/settings/', () => HttpResponse.json(settings)),
      http.put('/api/v1/settings/', async ({ request }) => {
        const body = (await request.json()) as Record<string, unknown>;
        saves.push(body);
        return HttpResponse.json({ ...settings, ...body });
      }),
      http.get('/api/v1/printers/', () => HttpResponse.json([])),
      http.get('/api/v1/smart-plugs/', () => HttpResponse.json([])),
      http.get('/api/v1/notifications/', () => HttpResponse.json([])),
      http.get('/api/v1/api-keys/', () => HttpResponse.json([])),
      http.get('/api/v1/mqtt/status', () => HttpResponse.json({ enabled: false })),
      http.get('/api/v1/virtual-printer/status', () => HttpResponse.json({ running: false })),
      http.get('/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: false, requires_setup: false })),
      http.get('/api/v1/external-links/', () => HttpResponse.json([])),
    );
  });

  async function openNetwork() {
    const user = userEvent.setup();
    render(<SettingsPage />);
    await screen.findByText('Date Format');
    await user.click(screen.getByText('Network'));
    await new Promise((resolve) => setTimeout(resolve, 200));
  }

  it('shows the environment value read-only with an explanation', async () => {
    await openNetwork();

    const field = await screen.findByDisplayValue('https://print.example.com');
    expect(field).toBeDisabled();
    expect(screen.getByText(/PRINTBUDDY_EXTERNAL_URL environment variable/)).toBeInTheDocument();
  });

  it('does not write anything back while the environment pins it', async () => {
    await openNetwork();
    await screen.findByDisplayValue('https://print.example.com');
    await new Promise((resolve) => setTimeout(resolve, 1500));

    expect(saves).toEqual([]);
  });
});
