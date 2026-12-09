// Serviço isolado e socket simulado: nenhum acesso à rede do WhatsApp.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const net = require('node:net');
const path = require('node:path');
const fs = require('node:fs');
const os = require('node:os');
const { setTimeout: delay } = require('node:timers/promises');

async function startService(t, extraEnv = {}) {
    const listener = net.createServer();
    await new Promise(resolve => listener.listen(0, '127.0.0.1', resolve));
    const port = listener.address().port;
    await new Promise(resolve => listener.close(resolve));
    const child = spawn(process.execPath, [path.join(__dirname, 'server.js')], {
        env: { ...process.env, NODE_ENV: 'test', WHATSAPP_TEST_PORT: String(port), ...extraEnv },
        stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true,
    });
    let logs = '';
    child.stdout.on('data', data => { logs += data; });
    child.stderr.on('data', data => { logs += data; });
    t.after(async () => {
        if (child.exitCode === null) {
            const closed = new Promise(resolve => child.once('exit', resolve));
            child.kill();
            await closed;
        }
    });
    const base = `http://127.0.0.1:${port}`;
    let ready = false;
    for (let i = 0; i < 100; i++) {
        try {
            const status = await fetch(`${base}/status`);
            if (status.ok) { ready = true; break; }
        } catch (_) { /* aguardando processo isolado */ }
        await delay(100);
    }
    assert.ok(ready, logs);
    return { base, logs: () => logs, stop: async () => {
        if (child.exitCode === null) {
            const closed = new Promise(resolve => child.once('exit', resolve));
            child.kill();
            await closed;
        }
    } };
}

test('contrato legado e acompanhamento Bladder compartilham a fila sem duplicar', async (t) => {
    const { base, logs } = await startService(t);
    const send = body => fetch(`${base}/send`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const health = await (await fetch(`${base}/status`)).json();
    assert.equal(health.tracking_version, 2);
    assert.equal(health.production_shift_tracking, true);
    assert.equal(health.connected, true);

    // Contrato dos módulos existentes continua retornando 202.
    assert.equal((await send({ numero: '5585999999999', mensagem: 'Contrato legado' })).status, 202);
    const id = 'bladder-00000000-0000-0000-0000-000000000001';
    const payload = { numero: '5585999999999', mensagem: 'Resumo Bladder simulado', origem: 'bladder', message_id: id };
    assert.equal((await send(payload)).status, 202);
    assert.equal((await send(payload)).status, 200);
    await delay(80);
    const record = await (await fetch(`${base}/messages/${id}`)).json();
    assert.equal(record.status, 'server_ack');
    assert.equal((logs().match(/\[MOCK SEND\].*Resumo Bladder simulado/g) || []).length, 1);
    const another = { ...payload, message_id: 'bladder-00000000-0000-0000-0000-000000000002' };
    assert.equal((await send(another)).status, 429);

    // Um módulo legado ainda pode enviar enquanto o Bladder está limitado.
    assert.equal((await send({ numero: '123456@g.us', mensagem: 'Outro modulo' })).status, 202);
    assert.equal((await fetch(`${base}/messages/bladder-desconhecido`)).status, 404);
});

test('sem confirmação real o serviço HTTP não informa sucesso', async t => {
    const { base } = await startService(t);
    const id = 'bladder-00000000-0000-0000-0000-000000000001';
    const response = await fetch(`${base}/send`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ numero: '5585999999999', mensagem: 'NO_ACK resumo', origem: 'bladder', message_id: id }),
    });
    assert.equal(response.status, 202);
    await delay(80);
    const record = await (await fetch(`${base}/messages/${id}`)).json();
    assert.equal(record.status, 'submitted');
});

test('relatório de turno usa identificador rastreável e não duplica destinatário', async t => {
    const { base, logs } = await startService(t);
    const payload = {
        numero: '123456@g.us', mensagem: 'PRODUCAO TURNO TESTE',
        origem: 'producao_turno', message_id: 'producao-turno-123',
    };
    const send = body => fetch(`${base}/send`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    });
    assert.equal((await send(payload)).status, 202);
    assert.equal((await send(payload)).status, 200);
    await delay(80);
    const record = await (await fetch(`${base}/messages/producao-turno-123`)).json();
    assert.equal(record.status, 'server_ack');
    assert.equal((logs().match(/\[MOCK SEND\].*PRODUCAO TURNO TESTE/g) || []).length, 1);
    assert.equal((await send({...payload, message_id: 'producao-turno-invalido'})).status, 400);
    assert.equal((await send({...payload, message_id: undefined})).status, 400);
});

test('consulta de disponibilidade libera proteção após o intervalo sem exigir novo envio', async t => {
    const { base } = await startService(t);
    for (let i = 0; i < 3; i++) {
        const response = await fetch(`${base}/send`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ numero: '5585999999999', mensagem: 'FAIL_TRIGGER' }),
        });
        assert.equal(response.status, 202);
        await delay(30);
    }
    assert.equal((await (await fetch(`${base}/status`)).json()).circuitTripped, true);
    await delay(1100);
    assert.equal((await (await fetch(`${base}/status`)).json()).circuitTripped, false);
});

test('cinco despachos globais por janela; sexta mensagem aguarda na fila compartilhada', async t => {
    const { base, logs } = await startService(t);
    const send = body => fetch(`${base}/send`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const bodies = [
        { numero: '5585999999999', mensagem: 'Manutenção 1' },
        { numero: '5585999999999', mensagem: 'Manutenção 2' },
        { numero: '5585999999999', mensagem: 'Produção' },
        { numero: '5585999999999', mensagem: 'Bladder', origem: 'bladder', message_id: 'bladder-00000000-0000-0000-0000-000000000123' },
        { numero: '123456@g.us', mensagem: 'Banda 1', origem: 'banda_rodagem_2', message_id: 'banda-00000000-0000-0000-0000-000000000123' },
        { numero: '123456@g.us', mensagem: 'Banda 2', origem: 'banda_rodagem_2', message_id: 'banda-00000000-0000-0000-0000-000000000124' },
    ];
    for (const body of bodies) assert.equal((await send(body)).status, 202);
    await delay(120);
    assert.equal((logs().match(/\[MOCK SEND\]/g) || []).length, 5);
    const queued = await (await fetch(`${base}/messages/banda-00000000-0000-0000-0000-000000000124`)).json();
    assert.equal(queued.status, 'queued');
    await delay(1100);
    assert.equal((logs().match(/\[MOCK SEND\]/g) || []).length, 6);
    assert.equal((await send(bodies[5])).status, 200);
    assert.equal((logs().match(/\[MOCK SEND\]/g) || []).length, 6);
});

test('nova instância recupera a janela global persistida', async t => {
    const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'banda-rate-'));
    t.after(() => fs.rmSync(directory, {recursive:true, force:true}));
    const stateFile = path.join(directory, 'dispatch.json');
    const env = {WHATSAPP_DISPATCH_STATE_FILE:stateFile, WHATSAPP_TEST_WINDOW_MS:'3000'};
    const first = await startService(t, env);
    const send = (base, index) => fetch(`${base}/send`, {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({numero:'123456@g.us',mensagem:`Janela ${index}`})});
    for (let index=0; index<5; index++) assert.equal((await send(first.base,index)).status,202);
    await delay(150);
    assert.equal((first.logs().match(/\[MOCK SEND\]/g)||[]).length,5);
    const second = await startService(t, env);
    assert.equal((await send(second.base,6)).status,202);
    await delay(120);
    assert.equal((second.logs().match(/\[MOCK SEND\]/g)||[]).length,0);
    await delay(3100);
    assert.equal((second.logs().match(/\[MOCK SEND\]/g)||[]).length,1);
});
