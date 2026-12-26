const { test, expect } = require('@playwright/test');
const fs = require('fs');
const path = require('path');

const ui = fs.readFileSync(path.join(__dirname, '..', 'src', 'ui.html'), 'utf8');

function makeSfo(format, width) {
  const entries = [
    { key: 'TITLE_ID', format: 0x0204, value: Buffer.from('PPSA25642\0') },
    { key: 'SAVEDATA_BLOCKS', format, value: Buffer.alloc(width) },
    { key: 'SYSTEM_BLOCKS', format, value: Buffer.alloc(width) },
  ];
  if (width === 8) {
    entries[1].value.writeBigUInt64LE(165n);
    entries[2].value.writeBigUInt64LE(165n);
  } else {
    entries[1].value.writeUInt32LE(165);
    entries[2].value.writeUInt32LE(165);
  }
  const keyOffset = 20 + entries.length * 16;
  const keys = [];
  let keyBytes = 0;
  for (const entry of entries) {
    entry.keyOffset = keyBytes;
    const encoded = Buffer.from(entry.key + '\0');
    keys.push(encoded);
    keyBytes += encoded.length;
  }
  const dataOffset = keyOffset + keyBytes;
  let valueBytes = 0;
  for (const entry of entries) {
    entry.valueOffset = valueBytes;
    valueBytes += entry.value.length;
  }
  const sfo = Buffer.alloc(dataOffset + valueBytes);
  sfo.writeUInt32LE(0x46535000, 0);
  sfo.writeUInt32LE(0x101, 4);
  sfo.writeUInt32LE(keyOffset, 8);
  sfo.writeUInt32LE(dataOffset, 12);
  sfo.writeUInt32LE(entries.length, 16);
  entries.forEach((entry, index) => {
    const offset = 20 + index * 16;
    sfo.writeUInt16LE(entry.keyOffset, offset);
    sfo.writeUInt16LE(entry.format, offset + 2);
    sfo.writeUInt32LE(entry.value.length, offset + 4);
    sfo.writeUInt32LE(entry.value.length, offset + 8);
    sfo.writeUInt32LE(entry.valueOffset, offset + 12);
    entry.value.copy(sfo, dataOffset + entry.valueOffset);
  });
  Buffer.concat(keys).copy(sfo, keyOffset);
  return sfo;
}

function crc32(bytes) {
  let crc = 0xffffffff;
  for (const byte of bytes) {
    crc ^= byte;
    for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ ((crc & 1) ? 0xedb88320 : 0);
  }
  return (crc ^ 0xffffffff) >>> 0;
}

function storedZip(entries) {
  const parts = [], directory = [];
  let offset = 0;
  for (const [name, value] of entries) {
    const path = Buffer.from(name), data = Buffer.from(value), crc = crc32(data);
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50, 0);
    local.writeUInt16LE(20, 4);
    local.writeUInt32LE(crc, 14);
    local.writeUInt32LE(data.length, 18);
    local.writeUInt32LE(data.length, 22);
    local.writeUInt16LE(path.length, 26);
    const central = Buffer.alloc(46);
    central.writeUInt32LE(0x02014b50, 0);
    central.writeUInt16LE(20, 4);
    central.writeUInt16LE(20, 6);
    central.writeUInt32LE(crc, 16);
    central.writeUInt32LE(data.length, 20);
    central.writeUInt32LE(data.length, 24);
    central.writeUInt16LE(path.length, 28);
    central.writeUInt32LE(offset, 42);
    parts.push(local, path, data);
    directory.push(central, path);
    offset += local.length + path.length + data.length;
  }
  const cd = Buffer.concat(directory);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(entries.length, 8);
  end.writeUInt16LE(entries.length, 10);
  end.writeUInt32LE(cd.length, 12);
  end.writeUInt32LE(offset, 16);
  return Buffer.concat([...parts, cd, end]);
}

function zipNames(zip) {
  const end = zip.length - 22;
  const count = zip.readUInt16LE(end + 10);
  let offset = zip.readUInt32LE(end + 16), pos = 0;
  const names = [];
  for (let i = 0; i < count; i++) {
    expect(zip.readUInt32LE(offset + pos)).toBe(0x02014b50);
    const length = zip.readUInt16LE(offset + pos + 28);
    names.push(zip.subarray(offset + pos + 46, offset + pos + 46 + length).toString());
    pos += 46 + length + zip.readUInt16LE(offset + pos + 30) + zip.readUInt16LE(offset + pos + 32);
  }
  return names;
}

function json(route, body) {
  return route.fulfill({ contentType: 'application/json', body: JSON.stringify(body) });
}

async function openApp(page, handlers = {}) {
  await page.route('http://savemgr.local/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/' || url.pathname === '/index.html')
      return route.fulfill({ contentType: 'text/html', body: ui });
    if (url.pathname === '/api/users')
      return json(route, { users: [{ id: '18c60ea3', name: 'test-user' }] });
    if (url.pathname === '/api/saves') return json(route, { saves: [] });
    if (url.pathname === '/api/transfer_begin')
      return json(route, { ok: true, id: '0123456789abcdef' });
    const handler = handlers[url.pathname];
    if (handler) return handler(route, url);
    return json(route, { ok: true });
  });
  await page.goto('/');
  await page.waitForFunction(() => typeof encDrop === 'function' && curUid === '18c60ea3');
}

async function openEncrypt(page) {
  await page.locator('nav .tab[data-tab="encrypt"]').click();
  await expect(page.getByRole('button', { name: 'Browse ZIP', exact: true })).toBeVisible();
}

test('batch decrypt preserves HTOS folders without duplicate root sidecars', async ({ page }) => {
  await openApp(page);
  const first = storedZip([
    ['sdimg_DATA/sce_sys/param.sfo', 'sfo'],
    ['chives.json', '{"schema_version":1}'],
  ]);
  const second = storedZip([
    ['sdimg_DATA/sce_sys/param.sfo', 'sfo2'],
    ['chives.json', '{"schema_version":1,"other":2}'],
  ]);
  const output = await page.evaluate(async ({ first, second }) => {
    const archive = createDecryptArchive();
    await archive.add(new Blob([new Uint8Array(first)]), 'sdimg_DATA');
    await archive.add(new Blob([new Uint8Array(second)]), 'sdimg_DATA');
    return Array.from(new Uint8Array(await archive.build().arrayBuffer()));
  }, { first: Array.from(first), second: Array.from(second) });
  expect(zipNames(Buffer.from(output)).sort()).toEqual([
    'chives.json', 'sdimg_DATA/sce_sys/param.sfo',
    'sdimg_DATA_2/chives.json', 'sdimg_DATA_2/sce_sys/param.sfo',
  ]);
});

const oldChives = {
  schema_version: 1,
  platform: 'PS5',
  title_id: 'PPSA25642',
  encrypted_name: 'sdimg_AchievementsSaveData',
  original_image_size_bytes: 33554432,
  pfs: {
    version: 2,
    block_size_bytes: 32768,
    block_count: 1024,
    mode_raw: 13,
    backup_header_count: 1,
    fs_ext: 0,
  },
};

for (const legacy of [false, true]) {
  test(`Encrypt accepts a ZIP and ${legacy ? 'keeps the fallback name without' : 'preserves'} encrypted_name`, async ({ page }) => {
    let uploaded = false;
    await openApp(page, {
      '/api/encrypt_upload': async route => {
        uploaded = true;
        expect(route.request().headers()['x-garlic-transfer']).toBe('0123456789abcdef');
        await json(route, { ok: true, size: 21626880, warning: '',
          ...(legacy ? {} : { encrypted_name: 'sdimg_DATA' }) });
      },
      '/api/encrypt_download': route => route.fulfill({
        contentType: 'application/zip', body: Buffer.from([2, 0]),
      }),
    });
    await openEncrypt(page);
    const chooser = page.waitForEvent('filechooser');
    await page.getByRole('button', { name: 'Browse ZIP', exact: true }).click();
    await (await chooser).setFiles({ name: 'ff.zip', mimeType: 'application/zip', buffer: Buffer.from('zip') });
    await expect(page.locator('#encryptSelection')).toContainText('1 ZIP archive(s): ff.zip');
    const downloaded = page.waitForEvent('download');
    await page.locator('#encryptSelection').getByRole('button', { name: 'Encrypt', exact: true }).click();
    expect((await downloaded).suggestedFilename()).toBe(legacy ? 'ff_enc.zip' : 'sdimg_DATA.zip');
    await expect(page.locator('#log')).toContainText('Encrypted save download started');
    expect(uploaded).toBe(true);
  });
}

for (const [label, format, width] of [
  ['0x0004 eight-byte', 0x0004, 8],
  ['0x0404 four-byte', 0x0404, 4],
]) {
  test(`folder encryption recovers legacy geometry from ${label} SFO fields`, async ({ page }) => {
    let geometry = null;
    const uploads = [];
    await openApp(page, {
      '/api/create_pfs': async route => {
        geometry = route.request().postDataJSON();
        await json(route, { ok: true, key_recovered: true, native_allocation: true });
      },
      '/api/upload_file': async (route, url) => {
        uploads.push(url.searchParams.get('name'));
        await json(route, { ok: true });
      },
      '/api/download_new': route => route.fulfill({
        contentType: 'application/octet-stream', body: Buffer.from([2, 0]),
      }),
    });
    await openEncrypt(page);
    await page.evaluate(async ({ sfo, chives, keystone, payload }) => {
      const decode = value => Uint8Array.from(atob(value), char => char.charCodeAt(0));
      const file = (name, data) => {
        const result = new File([decode(data)], name.split('/').pop());
        result._path = name;
        return result;
      };
      await encDrop([
        file('ff/chives.json', chives),
        file('ff/sce_sys/param.sfo', sfo),
        file('ff/sce_sys/keystone', keystone),
        file('ff/ue4savegame.dpx.sav', payload),
      ], 'ff', null);
    }, {
      sfo: makeSfo(format, width).toString('base64'),
      chives: Buffer.from(JSON.stringify(oldChives)).toString('base64'),
      keystone: Buffer.alloc(96).toString('base64'),
      payload: Buffer.alloc(2233).toString('base64'),
    });
    const downloaded = page.waitForEvent('download');
    await page.locator('#encryptSelection').getByRole('button', { name: 'Encrypt', exact: true }).click();
    expect((await downloaded).suggestedFilename()).toBe('sdimg_AchievementsSaveData.zip');
    expect(geometry.encrypted_name).toBe('sdimg_AchievementsSaveData');
    expect(geometry.pfs).toEqual({
      version: 2,
      block_size_bytes: 65536,
      block_count: 330,
      mode_raw: 13,
      backup_header_count: 1,
      fs_ext: 165,
    });
    expect(geometry.original_image_size_bytes).toBe(21626880);
    expect(uploads).toEqual(['sce_sys/param.sfo', 'sce_sys/keystone', 'ue4savegame.dpx.sav']);
    await expect(page.locator('#log')).toContainText('Recovered PFS geometry from param.sfo');
  });
}

test('folder encryption without encrypted_name keeps the legacy fallback', async ({ page }) => {
  let geometry = null;
  await openApp(page, {
    '/api/create_pfs': async route => {
      geometry = route.request().postDataJSON();
      await json(route, { ok: true, key_recovered: true, native_allocation: true });
    },
    '/api/download_new': route => route.fulfill({
      contentType: 'application/zip', body: Buffer.from([2, 0]),
    }),
  });
  await openEncrypt(page);
  await page.evaluate(async ({ sfo, chives, keystone }) => {
    const decode = value => Uint8Array.from(atob(value), char => char.charCodeAt(0));
    const file = (name, data) => {
      const result = new File([decode(data)], name.split('/').pop());
      result._path = name;
      return result;
    };
    await encDrop([
      file('legacy_save/chives.json', chives),
      file('legacy_save/sce_sys/param.sfo', sfo),
      file('legacy_save/sce_sys/keystone', keystone),
    ], 'legacy_save', null);
  }, {
    sfo: makeSfo(0x0004, 8).toString('base64'),
    chives: Buffer.from(JSON.stringify({ ...oldChives, encrypted_name: undefined })).toString('base64'),
    keystone: Buffer.alloc(96).toString('base64'),
  });
  const downloaded = page.waitForEvent('download');
  await page.locator('#encryptSelection').getByRole('button', { name: 'Encrypt', exact: true }).click();
  expect((await downloaded).suggestedFilename()).toBe('legacy_save_enc.zip');
  expect(geometry.encrypted_name).toBeUndefined();
});

for (const outcome of ['failure', 'success']) {
  test(`import reports native ${outcome} without claiming a false success`, async ({ page }) => {
    const failure = 'Zero fs_ext does not match the source-bound physical-SFO profile; output withheld; output was not published or installed';
    await openApp(page, {
      '/api/import_encrypted': route => json(route, {
        ok: true, title_id: 'PPSA25642', dir_name: 'AchievementsSaveData',
        match: true, exists: false,
      }),
      '/api/import_finish': route => json(route, outcome === 'failure'
        ? { error: failure }
        : { ok: true, title_id: 'PPSA25642', dir_name: 'AchievementsSaveData', exists: false, warning: '' }),
    });
    await page.locator('nav .tab[data-tab="import"]').click();
    const chooser = page.waitForEvent('filechooser');
    await page.getByRole('button', { name: 'Browse File', exact: true }).click();
    await (await chooser).setFiles({
      name: 'sdimg_AchievementsSaveData_dec_enc', mimeType: 'application/octet-stream',
      buffer: Buffer.from([2, 0]),
    });
    if (outcome === 'failure') {
      await expect(page.locator('#log')).toContainText(failure);
      await expect(page.locator('#log')).toContainText('Import: 0 succeeded, 1 failed, 0 skipped');
      await expect(page.locator('#log')).not.toContainText('Import complete:');
    } else {
      await expect(page.locator('#log')).toContainText('Import complete: PPSA25642/AchievementsSaveData (new)');
    }
  });
}

test('decrypted folder import passes SFO geometry into PFS creation', async ({ page }) => {
  let geometry = null;
  const uploads = [];
  await openApp(page, {
    '/api/create_pfs': async route => {
      geometry = route.request().postDataJSON();
      await json(route, { ok: true, key_recovered: true, native_allocation: true });
    },
    '/api/upload_file': async (route, url) => {
      uploads.push(url.searchParams.get('name'));
      await json(route, { ok: true });
    },
    '/api/import_check': route => json(route, { exists: false }),
    '/api/import_finish': route => json(route, {
      ok: true, title_id: 'PPSA25642', dir_name: 'AchievementsSaveData', exists: false, warning: '',
    }),
  });
  await page.locator('nav .tab[data-tab="import"]').click();
  await page.evaluate(async ({ sfo, chives, keystone, payload }) => {
    const decode = value => Uint8Array.from(atob(value), char => char.charCodeAt(0));
    const file = (name, data) => {
      const result = new File([decode(data)], name.split('/').pop());
      result._path = name;
      return result;
    };
    await importDrop([
      file('ff/chives.json', chives),
      file('ff/sce_sys/param.sfo', sfo),
      file('ff/sce_sys/keystone', keystone),
      file('ff/ue4savegame.dpx.sav', payload),
    ], 'ff', null);
  }, {
    sfo: makeSfo(0x0004, 8).toString('base64'),
    chives: Buffer.from(JSON.stringify(oldChives)).toString('base64'),
    keystone: Buffer.alloc(96).toString('base64'),
    payload: Buffer.alloc(2233).toString('base64'),
  });
  expect(geometry.pfs).toEqual({
    version: 2,
    block_size_bytes: 65536,
    block_count: 330,
    mode_raw: 13,
    backup_header_count: 1,
    fs_ext: 165,
  });
  expect(geometry.original_image_size_bytes).toBe(21626880);
  expect(uploads).toEqual(['sce_sys/param.sfo', 'sce_sys/keystone', 'ue4savegame.dpx.sav']);
  await expect(page.locator('#log')).toContainText('Import complete: PPSA25642/AchievementsSaveData (new)');
});

for (const count of [1, 2]) {
  test(`decrypted ZIP import processes ${count} save folder${count === 1 ? '' : 's'}`, async ({ page }) => {
    const geometries = [];
    const finished = [];
    const uploads = [];
    let encryptedUploads = 0;
    await openApp(page, {
      '/api/transfer_begin': route => json(route, { ok: true, id: '0123456789abcdef' }),
      '/api/transfer_end': route => json(route, { ok: true }),
      '/api/create_pfs': async route => {
        geometries.push(route.request().postDataJSON());
        await json(route, { ok: true, key_recovered: true, native_allocation: true });
      },
      '/api/upload_file': (route, url) => {
        uploads.push(url.searchParams.get('name'));
        return json(route, { ok: true });
      },
      '/api/import_check': route => json(route, { exists: false }),
      '/api/import_finish': async route => {
        finished.push(route.request().url());
        await json(route, { ok: true, title_id: 'PPSA25642', dir_name: 'AchievementsSaveData', exists: false, warning: '' });
      },
      '/api/import_encrypted': async route => {
        encryptedUploads++;
        await json(route, { error: 'decrypted ZIP must not use the encrypted-image endpoint' });
      },
    });
    const entries = [];
    for (let i = 0; i < count; i++) {
      entries.push(
        [`sdimg_SAVE${i}/chives.json`, JSON.stringify(oldChives)],
        [`sdimg_SAVE${i}/chives.dat`, Buffer.from(`inner metadata ${i}`)],
        [`sdimg_SAVE${i}/sce_sys/param.sfo`, makeSfo(0x0004, 8)],
        [`sdimg_SAVE${i}/sce_sys/keystone`, Buffer.alloc(96)],
        [`sdimg_SAVE${i}/SARC0000`, Buffer.alloc(2233, i + 1)],
      );
    }
    await page.evaluate(async ({ zip, name }) => {
      await importEncrypted([new File([new Uint8Array(zip)], name, {type: 'application/zip'})]);
    }, {zip: Array.from(storedZip(entries)), name: 'V2.1 PPSA38500.zip'});
    expect(geometries).toHaveLength(count);
    expect(finished).toHaveLength(count);
    expect(uploads.filter(name => name === 'chives.dat')).toHaveLength(count);
    expect(encryptedUploads).toBe(0);
    if (count === 1) await expect(page.locator('#log')).toContainText('Import complete: PPSA25642/AchievementsSaveData (new)');
    else await expect(page.locator('#log')).toContainText(`Import: ${count} succeeded, 0 failed, 0 skipped`);
  });
}

test('encrypted multi-save ZIP imports each raw PS5 image separately', async ({ page }) => {
  const imported = [];
  let decryptedCreateCalls = 0;
  await openApp(page, {
    '/api/transfer_begin': route => json(route, { ok: true, id: '0123456789abcdef' }),
    '/api/transfer_end': route => json(route, { ok: true }),
    '/api/import_encrypted': async route => {
      imported.push(route.request().url());
      await json(route, { ok: true, title_id: 'PPSA38500', dir_name: 'SARC0000', match: true, exists: false });
    },
    '/api/import_finish': route => json(route, {
      ok: true, title_id: 'PPSA38500', dir_name: 'SARC0000', exists: false, warning: '',
    }),
    '/api/create_pfs': async route => {
      decryptedCreateCalls++;
      await json(route, { ok: true });
    },
  });
  await page.evaluate(async zip => {
    await importEncrypted([new File([new Uint8Array(zip)], 'Grand_Theft_Auto_VI_PPSA38500_enc.zip', {type: 'application/zip'})]);
  }, Array.from(storedZip([
    ['sdimg_SAVEDATASARC0000', Buffer.alloc(128, 2)],
    ['sdimg_SAVEDATASARC0001', Buffer.alloc(256, 3)],
    ['sdimg_sce_sdmemory', Buffer.alloc(512, 4)],
  ])));
  expect(imported).toHaveLength(3);
  expect(decryptedCreateCalls).toBe(0);
  await expect(page.locator('#log')).toContainText('Import: 3 succeeded, 0 failed, 0 skipped');
});

test('decrypted automatic-backup setting defaults off and survives save', async ({ page }) => {
  const config = {
    enabled: false,
    provider: 'ftp',
    ftp: {},
    auto_backup: { enabled: true, poll_seconds: 5, settle_seconds: 15, decrypted: false },
    backup_targets: { local: { enabled: true, path: '/data/garlic/backups' } },
    google_drive: {},
  };
  let saved = null;
  await openApp(page, {
    '/api/settings/cloud': async route => {
      if (route.request().method() === 'POST') {
        saved = route.request().postDataJSON();
        config.auto_backup.decrypted = saved.auto_backup.decrypted;
        return json(route, { ok: true });
      }
      return json(route, { config });
    },
  });
  await page.locator('nav .tab[data-tab="settings"]').click();
  await page.locator('summary', { hasText: 'Automatic backup' }).click();
  const toggle = page.locator('#setAutoDecrypted');
  await expect(toggle).toBeVisible();
  await expect(toggle).not.toBeChecked();
  await toggle.check();
  await page.getByRole('button', { name: 'Save Settings', exact: true }).click();
  await expect.poll(() => saved && saved.auto_backup.decrypted).toBe(true);
  await expect(toggle).toBeChecked();
});

test('saves are named by path, and edits that were not installed are reported', async ({ page }) => {
  const asked = [];
  const note = answer => (route, url) => {
    asked.push([url.pathname, url.searchParams.get('save'), route.request().headers()['x-pmanager-request']]);
    return json(route, answer(url));
  };
  const usb = n => ({ title_id: 'CUSA00005', title_name: 'Game', save_name: 'sdimg_' + n, path: '/mnt/usb0/a b&c/sdimg_' + n, type: 'ps4', usb: true, uid: '' });
  await openApp(page, {
    '/api/import_usb_save': note(url => ({ ok: true, title_id: 'CUSA00005', dir_name: url.searchParams.get('save').slice(-1) })),
    '/api/delete_save': note(() => ({ ok: true })),
    '/api/unmount': note(() => ({ ok: false, mounted: false, error: 'Your changes are in /data/garlic/recovered/x' })),
  });
  await page.evaluate(saves => {
    S = saves; showConfirmModal = async () => true; load = async () => {};
    return importAllUsb('CUSA00005');
  }, [usb('A'), usb('B')]);
  await page.evaluate(() => deleteSave(1));
  await page.evaluate(() => { mt = true; si = 0; return um(); });
  expect(asked).toEqual([
    ['/api/import_usb_save', '/mnt/usb0/a b&c/sdimg_A', '1'],
    ['/api/import_usb_save', '/mnt/usb0/a b&c/sdimg_B', '1'],
    ['/api/delete_save', '/mnt/usb0/a b&c/sdimg_B', '1'],
    ['/api/unmount', null, '1'],
  ]);
  await expect(page.locator('#log')).toContainText('Your changes are in /data/garlic/recovered/x');
});

/* Stands in for the queue on the PS5. It finishes at the second look. */
function ps5Queue(calls) {
  const q = { items: [], running: false, stop: 0, power: false, message: '', hold: false, fails: () => false, looks: 0 };
  q.answer = route => {
    if (q.running && !q.hold && ++q.looks > 1) {
      for (const i of q.items) if (i.state === 'waiting' || i.state === 'running')
        Object.assign(i, q.stop && i.state === 'waiting' ? { state: 'cancelled', note: 'Queue stopped' }
          : q.fails(i) ? { state: 'failed', note: 'nope' } : { state: 'done', pct: 100 });
      q.running = false;
    }
    return json(route, { stop: q.stop, job: {}, queue: { running: q.running, power: q.power, message: q.message, items: q.items } });
  };
  q.post = (route, url) => {
    const body = route.request().postData() || '', command = url.pathname.split('/').pop() + url.search;
    calls.push(command + (body ? ' ' + body : ''));
    if (command === 'run') {
      const [head, ...games] = body.split('\n').map(l => l.split('\t'));
      q.items = games.flatMap(([id, name]) => head[1].split(',').map(dest => ({ id, name, dest, state: 'waiting', pct: 0 })));
      q.power = head[2] === '1';
    }
    if (command === 'retry') q.items.forEach(i => { if (i.state === 'failed') i.state = 'waiting'; });
    if (command === 'run' || command === 'retry') { q.running = true; q.stop = 0; q.looks = 0; q.items.find(i => i.state === 'waiting').state = 'running'; }
    if (command.startsWith('stop')) q.stop = q.running ? (url.search ? 2 : 1) : 0;
    if (command.startsWith('stop?')) q.items = q.items.filter(i => i.state === 'running');
    return json(route, { ok: true });
  };
  return q;
}

async function openBackups(page, usb, calls) {
  const queue = ps5Queue(calls);
  const save = id => ({ title_id: id, title_name: id, save_name: 'sdimg_A', type: 'ps5', uid: '18c60ea3' });
  await openApp(page, {
    '/api/usb_list': route => json(route, { usb, marked: usb }),
    '/api/settings/cloud': route => json(route, { config: { ftp_servers: [{ host: 'nas' }] } }),
    '/api/cloud/status': route => json(route, { running: false, last_ok: true }),
    '/api/queue': queue.answer,
    ...Object.fromEntries(['run', 'retry', 'stop', 'keepon'].map(c => ['/api/queue/' + c, queue.post])),
  });
  await page.locator('nav .tab[data-tab="browse"]').click();
  await expect(page.locator('#log .ll', { hasText: 'Loaded 0 saves' })).toHaveCount(2);
  await page.evaluate(saves => { S = saves; renderL(); }, [save('PPSA00001'), save('PPSA00002')]);
  return queue;
}

test('Back up all sends every game to cloud, USB and PS5 folder', async ({ page }) => {
  const calls = [];
  await openBackups(page, [0], calls);
  await page.locator('#bkAll').click();
  await expect(page.locator('#log')).toContainText('Local backup finished: 2/2', { timeout: 20000 });
  await expect(page.locator('#jobbar')).toContainText('Backup complete');
  await expect(page.locator('#jobPct')).toHaveText('100%');
  await page.locator('nav .tab[data-tab="queue"]').click();
  await expect(page.locator('.queue-row')).toHaveCount(6);
  await expect(page.locator('.queue-row.done')).toHaveCount(6);
  await page.getByRole('button', { name: 'Clear queue' }).click();
  await expect(page.locator('.queue-row')).toHaveCount(0);
  expect(calls).toEqual(['run 18c60ea3\tlocal,usb,cloud\t0\nPPSA00001\tPPSA00001\nPPSA00002\tPPSA00002', 'stop?clear=1']);
});

test('ticking a game narrows the backup and its button labels', async ({ page }) => {
  const calls = [];
  await openBackups(page, [0], calls);
  await expect(page.locator('#bkAll')).toContainText('Back up all');
  await page.locator('.bulk-cb').first().click();
  await expect(page.locator('#bkAll')).toContainText('Back up 1 game');
  await expect(page.locator('#bulkDumpAll')).toHaveCount(0);
  await page.locator('#bkLocal').click();
  await expect(page.locator('#log')).toContainText('Local backup finished: 1/1');
  expect(calls).toEqual(['run 18c60ea3\tlocal\t0\nPPSA00001\tPPSA00001']);
});

test('USB backup is refused when no drive is plugged in', async ({ page }) => {
  const calls = [];
  await openBackups(page, [], calls);
  await page.locator('#bkUsb').click();
  await expect(page.locator('#log')).toContainText('No USB drive has a file called save-here');
  expect(calls).toEqual([]);
});

test('several FTP servers are saved, and filling one needs no enable switch', async ({ page }) => {
  let saved = null;
  await openApp(page, {
    '/api/settings/cloud': route => {
      if (route.request().method() === 'POST') { saved = route.request().postDataJSON(); return json(route, { ok: true }); }
      return json(route, { config: { enabled: false } });
    },
  });
  await page.locator('nav .tab[data-tab="settings"]').click();
  await page.locator('.f-host').fill('nas.local');
  await page.locator('#addFtp').click();
  await page.locator('.f-host').nth(1).fill('backup.local');
  await page.locator('#addFtp').click();
  await page.getByRole('button', { name: 'Save Settings', exact: true }).click();
  await expect.poll(() => saved && saved.ftp_servers.map(f => f.host)).toEqual(['nas.local', 'backup.local']);
  expect(saved.enabled).toBe(true);
  expect(saved.backup_targets.ftp.enabled).toBe(true);
});

test('Home saves shortcuts and opens payload ports without launching anything', async ({ page }) => {
  let saved = null;
  const requests = [];
  page.on('request', r => requests.push(new URL(r.url()).pathname));
  await openApp(page, {
    '/api/home': route => {
      if (route.request().method() === 'POST') saved = route.request().postDataJSON();
      return json(route, saved || {});
    },
    '/api/pldmgr/payloads': route => json(route, { items: [{ id: 'ftpsrv', name: 'FTP server', version: '1.2', filename: 'ftpsrv.elf' }], usb: [] }),
  });
  await page.evaluate(() => loadHome());
  await expect(page.locator('.payloads')).toContainText('1 hidden');
  await expect(page.locator('.payload-card')).toHaveCount(0);
  await page.locator('#payloadEdit').click();
  await page.getByRole('button', { name: 'Set the port of FTP server' }).click();
  await expect(page.locator('.payload-card input')).toHaveCount(0);
  await page.getByRole('spinbutton', { name: 'Port of its web page' }).fill('2121');
  await page.locator('.modal').getByRole('button', { name: 'Save' }).click();
  await expect(page.locator('.payload-card a')).toHaveAttribute('href', 'http://savemgr.local:2121/');
  await page.locator('#linkName').fill('Web manager');
  await page.locator('#linkPort').fill('8080');
  await page.getByRole('button', { name: 'Add shortcut' }).click();
  await expect.poll(() => saved && saved.links).toEqual([{ name: 'Web manager', port: 8080 }]);
  expect(saved.ports).toEqual({ ftpsrv: 2121 });
  expect(requests.filter(p => /\/(load|launch)/i.test(p))).toEqual([]);
  await page.getByRole('button', { name: 'Hide FTP server' }).click();
  await expect.poll(() => saved.hiddenPayloads).toEqual(['ftpsrv']);
  await page.locator('#payloadEdit').click();
  await expect(page.locator('.payload-card')).toHaveCount(0);
  await page.locator('#payloadEdit').click();
  await page.getByRole('button', { name: 'Show FTP server' }).click();
  await expect.poll(() => saved.hiddenPayloads).toEqual([]);
});

test('Launch asks first and then starts the chosen payload', async ({ page }) => {
  const launched = [];
  await openApp(page, {
    '/api/pldmgr/payloads': route => json(route, { items: [{ slot: 'repo/ftpsrv@1a', id: 'ftpsrv', name: 'FTP server', filename: 'ftpsrv.elf' }] }),
    '/api/pldmgr/launch': route => { launched.push(route.request().url().split('?')[1]); return json(route, { ok: true }); },
  });
  await page.evaluate(() => loadHome());
  await page.locator('#payloadEdit').click();
  await page.getByRole('button', { name: 'Launch FTP server' }).click();
  await page.locator('#cmNo').click();
  expect(launched).toEqual([]);
  await page.getByRole('button', { name: 'Launch FTP server' }).click();
  await page.locator('#cmYes').click();
  await expect(page.locator('#log')).toContainText('FTP server launched');
  expect(launched).toEqual(['slot=repo%2Fftpsrv%401a']);
});

test('Logs page shows both logs, copies them and downloads a txt file', async ({ page }) => {
  let ps5Log = '[PManager] started\n';
  await openApp(page, {
    '/api/log': route => {
      if (route.request().method() === 'POST') { ps5Log += '[browser] ' + route.request().postData() + '\n'; return json(route, { ok: true }); }
      return route.fulfill({ contentType: 'text/plain', body: ps5Log });
    },
  });
  await page.locator('nav .tab[data-tab="logs"]').click();
  await expect(page.locator('#allLogs')).toContainText('[PManager] started');
  await expect(page.locator('#allLogs')).toContainText('Loaded 0 saves');
  await page.getByRole('button', { name: 'Copy to clipboard' }).click();
  await expect(page.locator('#logStatus')).toContainText('Copied');
  const downloaded = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download .txt' }).click();
  expect((await downloaded).suggestedFilename()).toMatch(/^pmanager-log-.*\.txt$/);
});

test('configured FTP servers are collapsed to their host and open on click', async ({ page }) => {
  await openApp(page, {
    '/api/settings/cloud': route => json(route, { config: { ftp_servers: [{ host: 'nas.local' }, { host: 'backup.local' }] } }),
  });
  await page.locator('nav .tab[data-tab="settings"]').click();
  const summary = page.locator('.ftp-server summary', { hasText: 'nas.local' });
  await expect(summary).toBeVisible();
  await expect(page.locator('.f-host').first()).toBeHidden();
  await summary.click();
  await expect(page.locator('.f-host').first()).toBeVisible();
  await expect(page.locator('.f-host').nth(1)).toBeHidden();
  await page.locator('#addFtp').click();
  await expect(page.locator('.f-host').nth(2)).toBeVisible();
});

test('A failed backup can be retried', async ({ page }) => {
  const calls = [];
  const queue = await openBackups(page, [0], calls);
  queue.fails = i => i.id === 'PPSA00002';
  await page.locator('#bkLocal').click();
  await page.locator('nav .tab[data-tab="queue"]').click();
  await expect(page.locator('.queue-row.failed')).toHaveCount(1);
  queue.fails = () => false;
  await page.getByRole('button', { name: 'Retry PPSA00002, Local backup' }).click();
  await expect(page.locator('.queue-row.done')).toHaveCount(2);
  expect(calls[1]).toBe('retry PPSA00002\tlocal');
});

test('Linking Google shows the code and a QR code, then confirms', async ({ page }) => {
  let linked = false;
  await openApp(page, {
    '/api/settings/cloud': route => json(route, { config: { google_drive: { client_id: 'abc', client_secret: '********', refresh_token: linked ? '********' : '' } } }),
    '/api/google/link/start': route => json(route, { state: 'pending', user_code: 'ABCD-EFGH', verification_url: 'https://www.google.com/device' }),
    '/api/google/link/poll': route => { const state = linked ? 'linked' : 'pending'; linked = true; return json(route, { state }); },
  });
  await page.locator('nav .tab[data-tab="settings"]').click();
  await page.locator('summary', { hasText: 'Google Drive' }).click();
  await page.getByRole('button', { name: 'Link Google account' }).click();
  await expect(page.locator('#googleCode strong')).toHaveText('ABCD-EFGH');
  await expect(page.locator('#googleCode svg')).toBeVisible();
  await expect(page.locator('#googleStatus')).toHaveText('A Google account is linked.', { timeout: 10000 });
});

test('Games show where they are backed up', async ({ page }) => {
  await openBackups(page, [], []);
  await page.route('**/api/backups*', route => json(route, { checking: false, checked_at: 1, places: [
    { id: 'ftp:nas:21:me', reachable: true, titles: ['PPSA00001'] },
    { id: 'ftp:second:21:me', reachable: true, titles: ['PPSA00001'] },
    { id: 'drive', reachable: true, titles: ['PPSA00001'] },
    { id: 'usb', reachable: false, titles: ['PPSA00001'] },
  ] }));
  await page.evaluate(() => { tab = 'browse'; return loadBackups(); });
  await expect(page.locator('.bk-tag', { hasText: 'Cloud' })).toHaveCount(1);
  await expect(page.locator('.bk-tag', { hasText: 'Cloud' })).toHaveAttribute('title', /nas, second/);
  await expect(page.locator('.bk-tag', { hasText: 'Drive' })).toHaveCount(1);
  await expect(page.locator('.bk-tag.stale')).toHaveText('USB');
  await expect(page.locator('.bk-tag.none')).toHaveText('Not backed up');
});

test('Power off asks twice and cancelling either step sends nothing', async ({ page }) => {
  const sent = [];
  await openApp(page, {
    '/api/power/off': route => {
      sent.push(route.request().headers()['x-pmanager-request']);
      return json(route, { ok: true });
    },
    '/api/power/status': route => json(route, { state: 'failed', message: 'stub refused' }),
  });
  await page.evaluate(() => { tab = 'home'; renderCt(); });
  const button = page.getByRole('button', { name: 'Power off PS5' });
  const dialog = page.getByRole('alertdialog');

  await button.click();
  await expect(dialog).toContainText('jailbreak');
  await dialog.getByRole('button', { name: 'Cancel' }).click();
  await button.click();
  await dialog.getByRole('button', { name: 'Continue' }).click();
  await expect(dialog.getByRole('button', { name: 'Cancel' })).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(dialog).toHaveCount(0);
  expect(sent).toEqual([]);

  await button.click();
  await dialog.getByRole('button', { name: 'Continue' }).click();
  await dialog.getByRole('button', { name: 'Power off', exact: true }).click();
  await expect(page.locator('#powerStatus')).toContainText('stub refused');
  expect(sent).toEqual(['1']);
});

test('The queue keeps its scroll position while it updates', async ({ page }) => {
  await openBackups(page, [], []);
  await page.evaluate(() => {
    loadSharedQueue = async () => {};
    backupQueue = Array.from({ length: 40 }, (_, i) => ({ dest: 'local', id: 'PPSA' + i, name: 'Game ' + i, state: 'waiting', fraction: 0, note: '' }));
    switchTab('queue');
  });
  await page.locator('.queue-page').evaluate(e => { e.scrollTop = 600; });
  await page.evaluate(() => { backupQueue[0].state = 'running'; backupQueue[0].fraction = 0.5; renderQueue(); });
  expect(await page.locator('.queue-page').evaluate(e => e.scrollTop)).toBe(600);
});

test('Back up all then power off needs two confirmations and stays on when a backup fails', async ({ page }) => {
  await openBackups(page, [], []);
  let offs = 0;
  await page.route('**/api/power/off', route => { offs++; return json(route, { ok: true }); });
  await page.evaluate(() => { switchTab('home'); });
  await page.getByRole('button', { name: 'Back up all, then power off' }).click();
  await page.getByRole('button', { name: 'Cancel' }).click();
  await page.getByRole('button', { name: 'Back up all, then power off' }).click();
  await page.getByRole('button', { name: 'Continue' }).click();
  await page.getByRole('button', { name: 'Cancel' }).click();
  expect(offs).toBe(0);
  for (const [result, expected] of [[{ failed: 1, total: 3 }, 0], [{ failed: 0, total: 3 }, 1]]) {
    await page.evaluate(async r => { bulkBackup = async () => r; await backupThenPowerOff(); }, result);
    expect(offs).toBe(expected);
  }
});

test('Settings confirms which USB drive is detected', async ({ page }) => {
  await openBackups(page, [], []);
  let marked = [];
  await page.route('**/api/usb_list', route => json(route, { usb: [0], marked }));
  await page.evaluate(() => { document.body.insertAdjacentHTML('beforeend', '<span id="usbTag"></span>'); return showUsbState(); });
  await expect(page.locator('#usbTag')).toHaveText('USB drive found, but no save-here file');
  marked = [2];
  await page.evaluate(() => showUsbState());
  await expect(page.locator('#usbTag')).toHaveText('USB drive detected: usb2');
});

test('Another browser sees the same queue and history', async ({ page }) => {
  const queue = await openBackups(page, [], []);
  Object.assign(queue, { running: true, hold: true, power: true, items: [
    { id: 'PPSA00001', dest: 'usb', name: 'Shared game', state: 'running', pct: 50 },
    { id: 'PPSA00002', dest: 'bad', name: 'x', state: '"><img src=x>', pct: 1 },
  ] });
  await page.route('**/api/history', route => json(route, { items: [{ at: 1, title: 'PPSA00001', target: 'usb', auto: true, ok: false, error: 'drive full' }] }));
  await page.evaluate(() => switchTab('queue'));
  await expect(page.locator('.queue-row')).toHaveCount(1);
  await expect(page.locator('.queue-row')).toContainText('50%');
  await expect(page.locator('.queue-page')).toContainText('You can close this page');
  await expect(page.getByRole('button', { name: 'Do not power off' })).toBeVisible();
  await expect(page.locator('.history-row')).toContainText('failed: drive full');
  Object.assign(queue, { running: false, power: false, message: 'Not powered off: 1 backup(s) failed' });
  queue.items[0].state = 'failed';
  await expect(page.locator('.queue-page')).toContainText('Not powered off: 1 backup(s) failed');
  await expect(page.getByRole('button', { name: 'Retry all failed' })).toBeVisible();
});

for (const [button, rows, command] of [['Stop queue', 2, 'stop'], ['Clear queue', 1, 'stop?clear=1']]) {
  test(button + ' lets the current game finish and starts no other', async ({ page }) => {
    const calls = [];
    const queue = await openBackups(page, [], calls);
    queue.hold = true;
    await page.locator('#bkLocal').click();
    await page.locator('nav .tab[data-tab="queue"]').click();
    await page.getByRole('button', { name: button }).click();
    await expect.poll(() => calls.at(-1)).toBe(command);
    queue.hold = false;
    await expect(page.locator('#jobTitle')).toHaveText('Backup stopped');
    await expect(page.locator('.queue-row')).toHaveCount(rows);
    if (rows > 1) await expect(page.locator('.queue-row.cancelled')).toContainText('Queue stopped');
  });
}

test('Google Drive uploads follow the queue and then this page powers off', async ({ page }) => {
  const calls = [];
  await openBackups(page, [], calls);
  let offs = 0;
  await page.route('**/api/settings/cloud', route => json(route, { config: { backup_targets: { google_drive: { enabled: true } } } }));
  await page.route('**/api/power/off', route => { offs++; return json(route, { ok: true }); });
  await page.evaluate(async () => {
    window.drive = [];
    googleDriveBackup = async url => { drive.push(url); };
    await backupThenPowerOff();
  });
  expect(calls[0]).toMatch(/^run 18c60ea3\tlocal\t0\n/);
  expect(await page.evaluate(() => drive.length)).toBe(2);
  expect(offs).toBe(1);
});

test('Without Google Drive the PS5 powers itself off after the queue', async ({ page }) => {
  const calls = [];
  await openBackups(page, [], calls);
  let offs = 0;
  await page.route('**/api/power/off', route => { offs++; return json(route, { ok: true }); });
  await page.evaluate(() => backupThenPowerOff());
  expect(calls[0]).toMatch(/^run 18c60ea3\tlocal,cloud\t1\n/);
  expect(offs).toBe(0);
});

test('Setting and removing the password from Settings', async ({ page }) => {
  const sent = [];
  await openApp(page, {
    '/api/password': route => {
      if (route.request().method() === 'GET') return json(route, { set: sent.at(-1) === '1234' });
      sent.push(route.request().postData() || '');
      return json(route, { ok: true });
    },
  });
  await page.locator('nav .tab[data-tab="settings"]').click();
  await page.locator('summary', { hasText: 'Password' }).click();
  await page.locator('#setPassword').fill('12');
  await page.getByRole('button', { name: 'Set password' }).click();
  await expect(page.locator('#passwordState')).toContainText('4 characters');
  await page.locator('#setPassword').fill('1234');
  await page.getByRole('button', { name: 'Set password' }).click();
  await expect(page.locator('#passwordState')).toHaveText('A password is set.');
  await page.getByRole('button', { name: 'Remove password' }).click();
  await expect(page.locator('#passwordState')).toContainText('No password');
  expect(sent).toEqual(['1234', '']);
});
