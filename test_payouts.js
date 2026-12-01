'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const payouts = require('./payouts.js');

test('pool metrics remain separate from verified receipt totals', () => {
  const view = payouts.buildPayoutView({
    status: 'ok',
    refreshSeconds: 600,
    assets: [{
      chain: 'PRL',
      asset: 'PRL',
      status: 'ok',
      confirmed: '1.00066414',
      today: '1.00066414',
      pending: '0',
      limitedTotal: '0',
      reference: {},
      pool: {
        source: 'herominers',
        unpaid: '0.13903009',
        unconfirmed: '0.066201',
        reportedPaid: '1.00066414',
        minimumPayout: '1',
        hashrate: '60047995031607',
        hashrate24h: '44871391024166.734',
        lastShareAt: 1795119419,
        observedAt: 1795119600
      }
    }],
    events: [],
    quotes: [],
    messages: []
  });

  assert.equal(view.assets[0].confirmedText, '1.00066414 PRL');
  assert.equal(view.assets[0].poolUnpaidText, '0.13903009 PRL');
  assert.equal(view.assets[0].poolUnconfirmedText, '0.066201 PRL');
  assert.equal(view.assets[0].poolReportedPaidText, '1.00066414 PRL');
  assert.equal(view.assets[0].poolHashrateText, '60.05 TH/s');
  assert.equal(view.assets[0].poolHashrate24hText, '44.87 TH/s');
});

test('pool metrics render in their own non-receipt table', () => {
  const poolBody = {
    children: [],
    replaceChildren(...rows) { this.children = rows; }
  };
  const root = {
    setAttribute() {},
    querySelector(selector) { return selector === '[data-payout-pools]' ? poolBody : null; }
  };
  const documentLike = {
    createElement() {
      return {
        children: [],
        textContent: '',
        setAttribute() {},
        appendChild(child) { this.children.push(child); }
      };
    }
  };
  const view = payouts.buildPayoutView({
    status: 'ok',
    assets: [{
      chain: 'PRL', asset: 'PRL', status: 'ok', reference: {},
      pool: {
        source: 'herominers', unpaid: '0.13903009', unconfirmed: '0.066201',
        reportedPaid: '1.00066414', hashrate: '60047995031607',
        hashrate24h: '44871391024166.734', lastShareAt: 1795119419,
        observedAt: 1795119600
      }
    }]
  });

  assert.equal(typeof payouts.renderPayoutView, 'function');
  payouts.renderPayoutView(root, view, documentLike);
  assert.equal(poolBody.children.length, 1);
  assert.deepEqual(poolBody.children[0].children.map(cell => cell.textContent), [
    'PRL', '0.13903009 PRL', '0.066201 PRL', '1.00066414 PRL',
    '60.05 TH/s', '44.87 TH/s', '2026-11-19T20:16:59.000Z',
    '2026-11-19T20:20:00.000Z', 'herominers'
  ]);
});

test('mount schedules the next real refresh using server metadata', async () => {
  let scheduled = null;
  const payload = {
    status: 'partial', refreshSeconds: 600, assets: [], events: [], quotes: [], messages: []
  };
  const view = await payouts.mountPayouts(null, {
    document: null,
    timeoutMs: 0,
    fetch: async () => ({ ok: true, json: async () => payload }),
    schedule: (callback, delay) => { scheduled = { callback, delay }; }
  });

  assert.equal(view.refreshSeconds, 600);
  assert.ok(scheduled);
  assert.equal(scheduled.delay, 600000);
  assert.equal(typeof scheduled.callback, 'function');
});
