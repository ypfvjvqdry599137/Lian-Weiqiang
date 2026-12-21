const { loadApp, loadPage } = require('../helpers/loadPage');

describe('Orders page', () => {
  let app;
  let page;

  beforeEach(() => {
    jest.clearAllMocks();
    app = loadApp();
    page = loadPage('pages/orders/orders');
    app.payWechatOrder = jest.fn().mockResolvedValue({
      message: '支付成功',
      order_status: 20
    });
    page.loadOrders = jest.fn();
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  test('continuePay calls the shared payment helper and refreshes the list', async () => {
    jest.useFakeTimers();

    await page.continuePay({
      currentTarget: {
        dataset: {
          sn: 'ORD202608160001'
        }
      }
    });

    expect(app.payWechatOrder).toHaveBeenCalledWith('ORD202608160001');
    expect(wx.showToast).toHaveBeenCalledWith({
      title: '支付成功',
      icon: 'success'
    });

    jest.runAllTimers();
    expect(page.loadOrders).toHaveBeenCalledTimes(1);
  });

  test('continuePay cancel shows a cancel toast', async () => {
    app.payWechatOrder = jest.fn().mockRejectedValue({
      errMsg: 'requestPayment:fail cancel'
    });

    await page.continuePay({
      currentTarget: {
        dataset: {
          sn: 'ORD202608160002'
        }
      }
    });

    expect(wx.showToast).toHaveBeenCalledWith({
      title: '已取消支付',
      icon: 'none'
    });
  });

  test('refunded orders are closed rather than pending', () => {
    page.setData({
      allOrders: [
        { order_sn: 'PENDING', order_status: 20 },
        { order_sn: 'CANCELED', order_status: 60 },
        { order_sn: 'REFUNDED', order_status: 70 }
      ],
      currentTab: 'pending'
    });

    page.filterOrders();
    expect(page.data.orders.map(order => order.order_sn)).toEqual(['PENDING']);

    page.setData({ currentTab: 'canceled' });
    page.filterOrders();
    expect(page.data.orders.map(order => order.order_sn)).toEqual(['CANCELED', 'REFUNDED']);
  });

  test('来自我的页面的订单状态入口筛选实际订单', () => {
    page.onLoad({ tab: 'preparing' });
    page.setData({ allOrders: [
      { order_sn: 'UNPAID', order_status: 10 },
      { order_sn: 'PREPARING', order_status: 20 },
      { order_sn: 'DELIVERING', order_status: 30 },
      { order_sn: 'REFUNDED', order_status: 70 }
    ] });
    page.filterOrders();
    expect(page.data.orders.map(order => order.order_sn)).toEqual(['PREPARING']);
    page.onLoad({ tab: 'delivering' });
    page.filterOrders();
    expect(page.data.orders.map(order => order.order_sn)).toEqual(['DELIVERING']);
  });
});
