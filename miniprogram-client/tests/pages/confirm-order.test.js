const { loadApp, loadPage } = require('../helpers/loadPage');

function mockRequestByUrl(rules) {
  wx.request.mockImplementation((cfg) => {
    const rule = rules.find((item) => cfg.url.includes(item.match));
    if (!rule) {
      throw new Error('Unexpected request: ' + cfg.url);
    }

    if (rule.fail) {
      if (typeof cfg.fail === 'function') {
        cfg.fail(rule.fail);
      }
      return;
    }

    if (typeof cfg.success === 'function') {
      cfg.success({
        statusCode: rule.statusCode || 200,
        data: rule.data
      });
    }
  });
}

describe('Confirm order page', () => {
  let app;
  let page;

  beforeEach(() => {
    jest.clearAllMocks();
    app = loadApp();
    page = loadPage('pages/confirm-order/confirm-order');
    app.ensureWechatUser = jest.fn().mockResolvedValue({ openid: 'openid-test' });
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  test('onLoad loads cart and delivery data', () => {
    app.globalData.selectedAddress = {
      id: 12,
      lng: '121.4737',
      lat: '31.2304',
      receiver_name: 'Li',
      receiver_phone: '13800000000',
      address: 'Shanghai'
    };

    mockRequestByUrl([
      {
        match: '/client/cart',
        data: {
          cart_items: [{ quantity: 2, item_price: '18.50' }],
          total_price: '18.50'
        }
      },
      {
        match: '/client/delivery-zones',
        data: {
          zones: [{ id: 1, zone_name: 'Central', delivery_fee: '5.00' }]
        }
      },
      {
        match: '/client/delivery/check',
        data: {
          available: true,
          zone_id: 1,
          zone_name: 'Central',
          radius: 3000,
          delivery_fee: '5.00',
          delivery_time: '30 min',
          distance: 1.2
        }
      }
    ]);

    page.onLoad();

    expect(page.data.products).toEqual([{ quantity: 2, item_price: '18.50' }]);
    expect(page.data.deliveryZones).toEqual([{ id: 1, zone_name: 'Central', delivery_fee: '5.00' }]);
    expect(page.data.inRange).toBe(true);
    expect(page.data.deliveryZone.zone_name).toBe('Central');
    expect(page.data.finalPrice).toBe('23.50');
  });

  test('checkDeliveryRange rejects invalid coordinates', () => {
    page.setData({
      selectedAddress: {
        lng: 'None',
        lat: '31.2304'
      },
      totalPrice: '12.00'
    });

    page.checkDeliveryRange();

    expect(wx.showToast).toHaveBeenCalledWith({
      title: '请选择带定位的收货地址',
      icon: 'none'
    });
    expect(page.data.inRange).toBe(false);
    expect(page.data.deliveryZone).toBe(null);
    expect(page.data.finalPrice).toBe('12.00');
  });

  test('shows delivery fee tiers and blocks orders below the minimum', () => {
    page.setData({
      selectedAddress: { id: 9 },
      inRange: true,
      deliveryZone: {
        id: 1, delivery_fee: '5.00', minimum_order_amount: '20.00',
        free_delivery_threshold: '30.00'
      },
      totalPrice: '16.00'
    });
    page.calculateFinalPrice();
    expect(page.data.minimumMet).toBe(false);
    expect(page.data.remainingMinimum).toBe('4.00');
    expect(page.data.remainingFreeDelivery).toBe('14.00');
    expect(page.data.effectiveDeliveryFee).toBe('5.00');
    expect(page.data.finalPrice).toBe('21.00');
    page.submitOrder();
    expect(wx.showToast).toHaveBeenCalledWith({ title: '还差¥4.00起送', icon: 'none' });
    expect(wx.request).not.toHaveBeenCalled();

    page.setData({ totalPrice: '20.00' });
    page.calculateFinalPrice();
    expect(page.data.minimumMet).toBe(true);
    expect(page.data.remainingFreeDelivery).toBe('10.00');
    expect(page.data.finalPrice).toBe('25.00');

    page.setData({ totalPrice: '30.00' });
    page.calculateFinalPrice();
    expect(page.data.effectiveDeliveryFee).toBe('0.00');
    expect(page.data.finalPrice).toBe('30.00');
    expect(page.data.isThresholdFree).toBe(true);
  });

  test('uses the server quote for two kilometer free delivery and outer tier', () => {
    page.setData({ totalPrice: '16.00', deliveryZone: {
      delivery_fee: '5.00', nearby_free_radius: 2000, distance: 2000,
      effective_delivery_fee: '0.00', quote_goods_total: '16.00',
      free_delivery_threshold: '30.00'
    } });
    page.calculateFinalPrice();
    expect(page.data.effectiveDeliveryFee).toBe('0.00');
    expect(page.data.finalPrice).toBe('16.00');
    expect(page.data.isThresholdFree).toBe(false);

    page.setData({ deliveryZone: {
      delivery_fee: '5.00', nearby_free_radius: 2000, distance: 2001,
      effective_delivery_fee: '5.00', quote_goods_total: '16.00',
      free_delivery_threshold: '30.00'
    } });
    page.calculateFinalPrice();
    expect(page.data.effectiveDeliveryFee).toBe('5.00');
    expect(page.data.finalPrice).toBe('21.00');

    page.setData({ totalPrice: '30.00' });
    page.calculateFinalPrice();
    expect(page.data.effectiveDeliveryFee).toBe('0.00');
    expect(page.data.finalPrice).toBe('30.00');
  });

  test('nearby quote keeps the base fee separate from the current charge', () => {
    app.globalData.selectedAddress = { id: 12, lng: '116.1', lat: '39.9' };
    page.setData({ selectedAddress: app.globalData.selectedAddress, totalPrice: '20.00' });
    mockRequestByUrl([{ match: '/client/delivery/check', data: {
      available: true, zone_id: 1, zone_name: 'Nearby', radius: 5000,
      nearby_free_radius: 2000, distance: 100,
      delivery_fee: '0.00', base_delivery_fee: '8.00',
      effective_delivery_fee: '0.00', free_delivery_threshold: '35.00'
    } }]);
    page.checkDeliveryRange();
    expect(page.data.deliveryZone.delivery_fee).toBe('8.00');
    expect(page.data.isNearbyFree).toBe(true);
    expect(page.data.effectiveDeliveryFee).toBe('0.00');
    expect(page.data.finalPrice).toBe('20.00');
  });

  test('checkout marks only scheduled morning delivery for a prominent notice', () => {
    page.setData({ selectedAddress: { id: 12, lng: '116.1', lat: '39.9' } });
    mockRequestByUrl([{ match: '/client/delivery/check', data: {
      available: true, zone_id: 1, zone_name: 'Central', delivery_fee: '0.00',
      delivery_schedule: { enabled: true, promise: '预计付款后40分钟送达' }
    } }]);
    page.checkDeliveryRange();
    expect(page.data.isMorningDelivery).toBe(false);

    mockRequestByUrl([{ match: '/client/delivery/check', data: {
      available: true, zone_id: 1, zone_name: 'Central', delivery_fee: '0.00',
      delivery_schedule: { enabled: true, promise: '2026-11-18 08:00–10:00 配送' }
    } }]);
    page.checkDeliveryRange();
    expect(page.data.isMorningDelivery).toBe(true);
  });

  test('checkout selects an available delivery window and sends its key', () => {
    page.setData({ selectedAddress: { id: 12, lng: '116.1', lat: '39.9' }, totalPrice: '20.00' });
    const options = [
      { key: '2026-11-17|16:00|18:00', label: '2026-11-17 16:00–18:00 配送', requires_cutoff_notice: false },
      { key: '2026-11-18|08:00|10:00', label: '2026-11-18 08:00–10:00 配送', requires_cutoff_notice: true }
    ];
    mockRequestByUrl([
      { match: '/client/delivery/check', data: {
        available: true, zone_id: 1, zone_name: 'Central', delivery_fee: '0.00',
        delivery_schedule: { enabled: true, slot_selection_enabled: true, options }
      } },
      { match: '/client/orders', data: { order_sn: 'SLOT-ORDER' } }
    ]);
    page.checkDeliveryRange();
    expect(page.data.selectedDeliverySlotKey).toBe(options[0].key);
    page.onDeliverySlotChange({ detail: { value: '1' } });
    expect(page.data.selectedDeliverySlotKey).toBe(options[1].key);
    expect(page.data.isMorningDelivery).toBe(true);
    page.payOrder = jest.fn();
    page.submitOrder();
    expect(wx.request.mock.calls.at(-1)[0].data.delivery_slot_key).toBe(options[1].key);
  });

  test('submitOrder validates before posting', () => {
    page.setData({ selectedAddress: null });
    page.submitOrder();

    expect(wx.showToast).toHaveBeenCalledWith({
      title: '请先选择收货地址',
      icon: 'none'
    });

    page.setData({
      selectedAddress: {
        id: 9,
        receiver_name: 'Li',
        receiver_phone: '13800000000',
        address: 'Shanghai'
      },
      inRange: false
    });
    page.submitOrder();

    expect(wx.showToast).toHaveBeenCalledWith({
      title: '当前地址不在配送范围内',
      icon: 'none'
    });

    page.setData({
      inRange: true,
      deliveryZone: null
    });
    page.submitOrder();

    expect(wx.showToast).toHaveBeenCalledWith({
      title: '请先选择配送区域',
      icon: 'none'
    });
  });

  test('submitOrder goes straight to payment without a confirmation modal or duplicate order', () => {
    mockRequestByUrl([
      {
        match: '/client/orders',
        data: { order_sn: 'ORD20260815001' }
      }
    ]);

    page.setData({
      selectedAddress: {
        id: 9,
        receiver_name: 'Li',
        receiver_phone: '13800000000',
        address: 'Shanghai'
      },
      inRange: true,
      deliveryZone: { id: 3 }
    });

    page.payOrder = jest.fn();
    page.submitOrder();
    expect(page.payOrder).toHaveBeenCalledWith('ORD20260815001');
    expect(wx.showModal).not.toHaveBeenCalled();
    page.submitOrder();
    expect(page.payOrder).toHaveBeenCalledTimes(1);
    expect(wx.request).toHaveBeenCalledTimes(1);
  });

  test('payOrder runs payment flow and redirects on success', async () => {
    jest.useFakeTimers();
    mockRequestByUrl([
      {
        match: '/client/orders/ORD20260815002/wechat-pay',
        data: {
          payment: {
            timeStamp: '1720000000',
            nonceStr: 'nonce',
            package: 'prepay_id=prepay123',
            signType: 'RSA',
            paySign: 'sign'
          }
        }
      },
      {
        match: '/client/orders/ORD20260815002/pay',
        data: {
          message: '支付成功',
          order_status: 20
        }
      }
    ]);

    wx.requestPayment.mockImplementation(({ success }) => {
      success({ errMsg: 'requestPayment:ok' });
    });

    await page.payOrder('ORD20260815002');
    jest.runAllTimers();

    expect(app.ensureWechatUser).toHaveBeenCalledTimes(1);
    expect(wx.requestPayment).toHaveBeenCalledTimes(1);
    expect(wx.showToast).toHaveBeenCalledWith({
      title: '支付成功',
      icon: 'success',
      duration: 2000
    });
    expect(wx.redirectTo).toHaveBeenCalledWith({
      url: '/pages/orders/orders'
    });
  });

  test('payOrder cancel returns to existing order so it can be retried', async () => {
    jest.useFakeTimers();
    mockRequestByUrl([
      {
        match: '/client/orders/ORD20260815003/wechat-pay',
        data: {
          payment: {
            timeStamp: '1720000000',
            nonceStr: 'nonce',
            package: 'prepay_id=prepay123',
            signType: 'RSA',
            paySign: 'sign'
          }
        }
      }
    ]);

    wx.requestPayment.mockImplementation(({ fail }) => {
      fail({ errMsg: 'requestPayment:fail cancel' });
    });

    await page.payOrder('ORD20260815003');
    jest.runAllTimers();

    expect(wx.showToast).toHaveBeenCalledWith({
      title: '已取消支付，可在订单中继续支付',
      icon: 'none'
    });
    expect(wx.redirectTo).toHaveBeenCalledWith({ url: '/pages/orders/orders' });
  });
});
