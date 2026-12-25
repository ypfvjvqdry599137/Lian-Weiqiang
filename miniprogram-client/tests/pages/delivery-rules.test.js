const { loadPage } = require('../helpers/loadPage');

describe('配送与运费规则', () => {
  let page;

  beforeEach(() => {
    page = loadPage('pages/delivery-rules/delivery-rules');
  });

  test('展示后台配置的区域、近距离免费与满额免配送费', () => {
    const request = jest.spyOn(getApp(), 'request').mockImplementation(options => {
      expect(options.url).toBe('/client/delivery-zones');
      options.success({ data: { rules_intro: '后台维护的说明', zones: [{
        id: 3,
        zone_name: '湖东片区',
        radius: 5000,
        nearby_free_radius: 2000,
        minimum_order_amount: '20.00',
        delivery_fee: '3.00',
        free_delivery_threshold: '80.00',
        delivery_time: '40分钟'
      }] } });
    });
    page.loadRules();
    expect(page.data.zones[0]).toEqual(expect.objectContaining({
      name: '湖东片区',
      radiusText: '配送范围：距区域中心 5 公里内',
      nearbyText: '2 公里内免费配送',
      minimumText: '商品满 ¥20.00 起送',
      feeText: '超出近距离免费范围时，配送费 ¥3.00',
      thresholdText: '商品满 ¥80.00 免配送费'
    }));
    expect(page.data.intro).toBe('后台维护的说明');
    request.mockRestore();
  });

  test('未设置免配送费门槛时不显示满额规则', () => {
    const request = jest.spyOn(getApp(), 'request').mockImplementation(options => {
      options.success({ data: { zones: [{
        id: 4, zone_name: '近郊', radius: 3000, nearby_free_radius: 0,
        minimum_order_amount: '0.00', delivery_fee: '5.00', free_delivery_threshold: null
      }] } });
    });
    page.loadRules();
    expect(page.data.zones[0].thresholdText).toBe('');
    expect(page.data.zones[0].feeText).toBe('配送费 ¥5.00');
    request.mockRestore();
  });
});
