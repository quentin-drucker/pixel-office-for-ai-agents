'use strict';
/* The live demo of the Codex Wing: one made-up job in place of a real server. The page itself is the one you install. */
(() => {
  const read = () => { try { return +(sessionStorage.demoCodex ||= Date.now() / 1000 - 75); } catch { return opened; } }, opened = Date.now() / 1000 - 75, LASTS = 170;
  // when it began (seconds into the job), how long it took, what kind, what it says, the command, what came back
  const STEPS = [[3, 0, 'say', 'I will read the order form first, then try to break the pickup rules.'], [7, 2, 'read', 'Read order-form.js', 'cat order-form.js', 'const closed = day => day === 1; // Mondays\n…'], [14, 2, 'read', 'Read the pickup tests', 'cat order-form.test.js', '14 tests'],
    [30, 0, 'say', 'The Monday rule looks right. **Late Sunday orders** need a closer look.'], [38, 9, 'test', 'Ran the form tests', 'npm test', '14 passed'], [62, 1, 'search', 'Searched for every use of the pickup date', 'rg pickupDay', 'order-form.js:31\norder-form.js:58'],
    [100, 0, 'say', 'Found something: a Sunday order after closing time can still ask for Monday.'], [112, LASTS - 114, 'test', 'Trying an order at 11:58 on a Sunday night', 'node try-late-order.js', 'Pickup day accepted: Monday']];
  const PLAN = [['Read the order form', 28], ['Check the pickup rules', 60], ['Try odd dates and times', LASTS - 4], ['Report what I found', LASTS]];
  const FOUND = [{ severity: 'high', title: 'Orders placed late on Sunday can be picked up on Monday', evidence: 'The form checks the day before the clock passes midnight, and the bakery is closed on Mondays.', recommendation: 'Check the pickup day again when the order is sent.', file: 'order-form.js', line: 58, confidence: 'high' },
    { severity: 'medium', title: 'A phone number with letters is accepted', evidence: 'The baker could not call back.', recommendation: 'Accept digits, spaces and a plus sign only.', file: 'order-form.js', line: 31, confidence: 'high' }];
  const GOAL = 'Look for cake orders the bakery could not fulfill.', id = 'demo-job', chat = 'demo-0';
  let stopped = 0;
  async function answer(path) {
    const now = Date.now() / 1000, from = read(), t = Math.min(now, stopped || now) - from, state = stopped ? 'stopped' : t < LASTS ? 'working' : 'done', done = state === 'done', q = new URLSearchParams(path.split('?')[1]);
    if (path.startsWith('/api/hello')) { // the page asks every server to prove that it knows the key; here that is "demo"
      const utf = s => new TextEncoder().encode(s), key = await crypto.subtle.importKey('raw', utf('demo'), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']), sign = await crypto.subtle.sign('HMAC', key, utf(`agent-office ${location.port} ${path.split('?')[1]}`));
      return { proof: [...new Uint8Array(sign)].map(b => b.toString(16).padStart(2, '0')).join('') };
    }
    if (path.startsWith('/api/office')) return { url: './' };
    if (path === '/api/stop') { stopped = now; return { ok: true }; }
    if (path.startsWith('/api/step')) { const [at, took, , , code, out] = STEPS[+q.get('n')]; return { code, out: t < at + took ? '' : out, exit: 0, running: t < at + took }; }
    if (path.startsWith('/api/raw')) return { text: 'Objective: ' + GOAL + '\n\nThis is a demo, so no real instructions were sent to Codex.' };
    if (path.startsWith('/api/run')) return { id, state, goal: GOAL, started: from, last: from + STEPS.filter(s => s[0] <= t).pop()[0], deadline: from + 900, timeout: 900, recorded: true, busy: state === 'working' && t > 112 ? STEPS[7][3] : '',
      steps: STEPS.filter(s => s[0] <= t).map(([at, took, kind, text, code]) => ({ t: from + at, ...(t >= at + took && { end: from + at + took }), kind, text, more: !!code, exit: 0 })), plan: PLAN.map(([text, by], i) => ({ text, status: t >= by || done ? 'completed' : !i || t >= PLAN[i - 1][1] ? 'in_progress' : 'pending' })),
      findings: done ? FOUND : [], summary: done ? 'The form is solid, with **two problems** to fix. The important one: late on a Sunday, a customer can still pick Monday.' : '', problem: '', tests: done ? ['The form tests: all 14 pass'] : [], questions: [], files: [], raw: ['brief'] };
    return { now, session: { id: 'codex-view' }, auto: true, office: chat, chats: { [chat]: { title: 'Harbor Street Bakery website', project: 'harbor-street-bakery' } }, runs: [{ id, title: 'Second opinion on the order form', chat, project: 'harbor-street-bakery', state, status: stopped ? 'stopped' : 'ok', started: from, secs: state === 'working' ? 0 : Math.round(Math.min(t, LASTS)), open: true, mode: 'review', effort: 'high', model: '', found: done ? 2 : null, verdict: done ? 'useful' : '', note: done ? 'Both were real. Fixed.' : '' }] };
  }
  window.fetch = async path => new Response(JSON.stringify(await answer(String(path))));
  if (!location.hash) location.hash = 'k=demo&chat=' + chat;
  addEventListener('DOMContentLoaded', () => {
    const tag = document.createElement('p'); tag.style.cssText = 'margin: 28px auto; padding: 0 16px; text-align: center; font-size: 14px;'; tag.textContent = 'Live demo. This job is made up: no real Codex is working here.'; document.body.append(tag);
  });
})();
