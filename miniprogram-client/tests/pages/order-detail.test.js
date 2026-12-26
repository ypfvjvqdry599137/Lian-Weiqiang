const { loadApp, loadPage } = require('../helpers/loadPage');

describe('Order detail page', () => {
  let app;
  let page;

  beforeEach(() => {
    jest.clearAllMocks();
    app = loadApp();
    page = loadPage('pages/order-detail/order-detail');
    app.payWechatOrder = jest.fn().mockResolvedValue({
      message: '支付成功',
      order_status: 20
    });
    page.loadOrderDetail = jest.fn();
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  test('continuePay calls the shared payment helper and refreshes the detail view', async () => {
    jest.useFakeTimers();
    page.setData({
      order: {
        order_sn: 'ORD202608160003',
        can_pay: true
      }
    });

    await page.continuePay();

    expect(app.payWechatOrder).toHaveBeenCalledWith('ORD202608160003');
    expect(wx.showToast).toHaveBeenCalledWith({
      title: '支付成功',
      icon: 'success'
    });

    jest.runAllTimers();
    expect(page.loadOrderDetail).toHaveBeenCalledWith('ORD202608160003');
  });

  test('continuePay cancel shows a cancel toast', async () => {
    app.payWechatOrder = jest.fn().mockRejectedValue({
      errMsg: 'requestPayment:fail cancel'
    });
    page.setData({
      order: {
        order_sn: 'ORD202608160004',
        can_pay: true
      }
    });

    await page.continuePay();

    expect(wx.showToast).toHaveBeenCalledWith({
      title: '已取消支付',
      icon: 'none'
    });
  });

  test('expired slot requires a new selection before payment', async () => {
    page.setData({
      order: { order_sn: 'ORDER-STALE', can_pay: true },
      slotNeedsSelection: true
    });
    await page.continuePay();
    expect(app.payWechatOrder).not.toHaveBeenCalled();
    expect(wx.showToast).toHaveBeenCalledWith({ title: '请先重新选择送达时段', icon: 'none' });
  });

  test('售后入口携带当前订单号', () => {
    page.setData({ order: { order_sn: 'ORD202612250001' } });
    page.goToCustomerService();
    expect(wx.navigateTo).toHaveBeenCalledWith({
      url: '/pages/customer-service/customer-service?sn=ORD202612250001'
    });
  });

  test('can apply the first available slot when the old slot expired', () => {
    const choice = { key: '2026-11-18|08:00|10:00', label: '次日上午配送' };
    app.request = jest.fn(({ success }) => success({ data: {} }));
    page.setData({ order: { order_sn: 'ORDER-STALE', can_pay: true, delivery_options: [choice] } });
    page.chooseFirstDeliverySlot();
    expect(app.request).toHaveBeenCalledWith(expect.objectContaining({
      url: '/client/orders/ORDER-STALE/delivery-slot',
      method: 'PUT', data: { delivery_slot_key: choice.key }
    }));
    expect(page.loadOrderDetail).toHaveBeenCalledWith('ORDER-STALE');
  });
});
