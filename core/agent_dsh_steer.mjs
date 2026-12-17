// One headless process, one stdin owner. No service, port or persisted profile edit.
import { createInterface } from 'node:readline';

export const name = 'solis-steer';

export function apply(ctx) {
  const lines = createInterface({ input: process.stdin, terminal: false });
  const emit = (type, fields = {}) => process.stdout.write(JSON.stringify({ type, ...fields }) + '\n');
  let started = false;
  const pending = new Map();
  ctx.on('session/event', (session, event) => {
    if (event.type !== 'user/message' || pending.get(event.data.id) !== session.id) return;
    pending.delete(event.data.id);
    emit('solis.applied', { id: event.data.id, sessionId: session.id });
  });
  lines.on('line', line => {
    const { id, sessionId, text } = JSON.parse(line);
    if (!started) {
      started = true;
      ctx.provide('solisInput', { task: text });
      return;
    }
    const agent = ctx.get('agents').get(sessionId);
    if (agent?.status !== 'running' || typeof agent.steer !== 'function') {
      emit('solis.rejected', { id, sessionId });
      return;
    }
    pending.set(id, sessionId);
    agent.steer({ id, role: 'user', source: { kind: 'user' }, content: [{ type: 'text', text }] });
    emit('solis.accepted', { id, sessionId });
  });
  ctx.on('dispose', () => lines.close());
  emit('solis.ready');
}
