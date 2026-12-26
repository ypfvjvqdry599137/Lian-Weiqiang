const { loadApp } = require('./helpers/loadPage');

function flushPromises() {
  return new Promise((resolve) => setImmediate(resolve));
}

describe('App authenticated requests', () => {
  let app;

  beforeEach(() => {
    app = loadApp();
    wx.request.mockReset();
    wx.login.mockReset();
    wx.showToast.mockReset();
  });

  test('cached session sends bearer token for private routes only', () => {
    wx.request.mockImplementation(({ success }) => success({ statusCode: 200, data: {} }));
    app.request({ url: '/client/orders' });
    app.request({ url: '/client/products' });
    expect(wx.request.mock.calls[0][0].header.Authorization).toBe('Bearer test-client-token');
    expect(wx.request.mock.calls[1][0].header.Authorization).toBeUndefined();
  });

  test('new session logs in before requesting private data', async () => {
    app.clearAuth();
    wx.login.mockImplementation(({ success }) => success({ code: 'wechat-code' }));
    wx.request.mockImplementation(({ url, success, header }) => {
      if (url.endsWith('/client/wechat/login')) {
        expect(header.Authorization).toBeUndefined();
        success({ statusCode: 200, data: { user: { id: 7, openid: 'openid-7' }, token: 'new-token' } });
      } else {
        expect(header.Authorization).toBe('Bearer new-token');
        success({ statusCode: 200, data: { orders: [] } });
      }
    });
    const onSuccess = jest.fn();
    app.request({ url: '/client/orders', success: onSuccess });
    await flushPromises();
    expect(onSuccess).toHaveBeenCalledTimes(1);
    expect(wx.request.mock.calls.map(([request]) => request.url)).toEqual([
      'https://xianpeiju.site/client/wechat/login',
      'https://xianpeiju.site/client/orders'
    ]);
  });

  test('expired session retries once with a fresh login', async () => {
    wx.login.mockImplementation(({ success }) => success({ code: 'renew-code' }));
    wx.request.mockImplementation(({ url, success, header }) => {
      if (url.endsWith('/client/wechat/login')) {
        success({ statusCode: 200, data: { user: { id: 7 }, token: 'renewed-token' } });
      } else if (header.Authorization === 'Bearer test-client-token') {
        success({ statusCode: 401, data: {} });
      } else {
        success({ statusCode: 200, data: { orders: [] } });
      }
    });
    const onSuccess = jest.fn();
    app.request({ url: '/client/orders', success: onSuccess });
    await flushPromises();
    expect(onSuccess).toHaveBeenCalledTimes(1);
    expect(wx.request).toHaveBeenCalledTimes(3);
    expect(app.globalData.authToken).toBe('renewed-token');
  });

  test('payment shows next-morning delivery arrangement before opening WeChat payment', async () => {
    wx.showModal.mockImplementation(({ success }) => success({ confirm: true }));
    wx.requestPayment.mockImplementation(({ success }) => success({}));
    wx.request.mockImplementation(({ url, success }) => {
      if (url.endsWith('/wechat-pay')) {
        success({ statusCode: 200, data: {
          payment: { package: 'prepay_id=test' },
          delivery_schedule: {
            enabled: true,
            is_scheduled_morning: true,
            promise: '2026-11-18 08:00–10:00 配送',
            cutoff_time: '18:00',
            morning_start: '08:00',
            morning_end: '10:00'
          }
        } });
      } else {
        success({ statusCode: 200, data: { order_status: 20 } });
      }
    });
    await app.payWechatOrder('ORDER-1');
    expect(wx.showModal).toHaveBeenCalledWith(expect.objectContaining({
      title: '请确认早间配送',
      content: expect.stringContaining('2026-11-18 08:00–10:00 配送')
    }));
    expect(wx.requestPayment).toHaveBeenCalledWith(expect.objectContaining({ package: 'prepay_id=test' }));
    expect(wx.request.mock.calls.map(([request]) => request.url)).toEqual([
      'https://xianpeiju.site/client/orders/ORDER-1/wechat-pay',
      'https://xianpeiju.site/client/orders/ORDER-1/pay'
    ]);
  });

  test('normal delivery opens WeChat payment without a schedule modal', async () => {
    wx.requestPayment.mockImplementation(({ success }) => success({}));
    wx.request.mockImplementation(({ url, success }) => {
      success({ statusCode: 200, data: url.endsWith('/wechat-pay') ? {
        payment: { package: 'prepay_id=test' },
        delivery_schedule: { enabled: true, is_scheduled_morning: false,
          promise: '预计付款后40分钟送达' }
      } : { order_status: 20 } });
    });
    await app.payWechatOrder('ORDER-NORMAL');
    expect(wx.showModal).not.toHaveBeenCalled();
    expect(wx.requestPayment).toHaveBeenCalledTimes(1);
  });

  test('chosen window only warns when payment is after the cutoff', async () => {
    wx.requestPayment.mockImplementation(({ success }) => success({}));
    wx.request.mockImplementation(({ url, success }) => {
      success({ statusCode: 200, data: url.endsWith('/wechat-pay') ? {
        payment: { package: 'prepay_id=test' },
        delivery_schedule: { enabled: true, slot_selection_enabled: true,
          selected_slot_key: '2026-11-18|08:00|10:00', is_scheduled_morning: true,
          requires_cutoff_notice: false, promise: '2026-11-18 08:00–10:00 配送' }
      } : { order_status: 20, delivery_promise: '2026-11-18 08:00–10:00 配送' } });
    });
    await app.payWechatOrder('ORDER-SELECTED');
    expect(wx.showModal).not.toHaveBeenCalled();
    expect(wx.requestPayment).toHaveBeenCalledTimes(1);
  });

  test('expired selected window blocks payment before opening WeChat', async () => {
    wx.request.mockImplementation(({ success }) => success({ statusCode: 409, data: {
      message: '配送时段已失效', delivery_options: []
    } }));
    await expect(app.payWechatOrder('ORDER-STALE')).rejects.toMatchObject({ statusCode: 409 });
    expect(wx.requestPayment).not.toHaveBeenCalled();
  });

  test('dated promise from an older server still warns before payment', async () => {
    wx.showModal.mockImplementation(({ success }) => success({ confirm: true }));
    wx.requestPayment.mockImplementation(({ success }) => success({}));
    wx.request.mockImplementation(({ url, success }) => {
      success({ statusCode: 200, data: url.endsWith('/wechat-pay') ? {
        payment: { package: 'prepay_id=test' },
        delivery_schedule: { enabled: true, promise: '2026-11-18 08:00–10:00 配送' }
      } : { order_status: 20 } });
    });
    await app.payWechatOrder('ORDER-OLD-SERVER');
    expect(wx.showModal).toHaveBeenCalledTimes(1);
    expect(wx.requestPayment).toHaveBeenCalledTimes(1);
  });

  test('declining delivery arrangement does not open WeChat payment', async () => {
    wx.showModal.mockImplementation(({ success }) => success({ cancel: true }));
    wx.request.mockImplementation(({ success }) => success({ statusCode: 200, data: {
      payment: { package: 'prepay_id=test' },
      delivery_schedule: { enabled: true, is_scheduled_morning: true,
        promise: '次日上午配送', cutoff_time: '18:00',
        morning_start: '08:00', morning_end: '10:00' }
    } }));
    await expect(app.payWechatOrder('ORDER-2')).rejects.toEqual({ errMsg: 'requestPayment:fail cancel' });
    expect(wx.requestPayment).not.toHaveBeenCalled();
    expect(wx.request).toHaveBeenCalledTimes(1);
  });
});
