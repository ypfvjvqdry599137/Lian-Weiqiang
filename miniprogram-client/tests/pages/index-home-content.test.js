const { loadPage } = require('../helpers/loadPage');

describe('首页内容由后台配置', () => {
  let page;

  beforeEach(() => {
    page = loadPage('pages/index/index');
  });

  test('加载后台横幅与公告', () => {
    const request = jest.spyOn(getApp(), 'request').mockImplementation(options => {
      options.success({ data: {
        banner_url: 'https://xianpeiju.site/uploads/products/banner.jpg',
        announcement: '今日配送正常'
      } });
    });
    page.loadHomeContent();
    expect(page.data.bannerUrl).toContain('banner.jpg');
    expect(page.data.announcement).toBe('今日配送正常');
    request.mockRestore();
  });

  test('分类使用后台顺序、名称和上传的图标', () => {
    const request = jest.spyOn(getApp(), 'request').mockImplementation(options => {
      options.success({ data: { categories: [
        { id: 9, name: '时令水果', icon: 'https://xianpeiju.site/uploads/products/fruit.jpg' },
        { id: 3, name: '青菜', icon: null }
      ] } });
    });
    page.loadCategories();
    expect(page.data.quickNavItems.map(item => item.name)).toEqual(['时令水果', '青菜', '更多分类']);
    expect(page.data.quickNavItems[0].icon).toContain('fruit.jpg');
    expect(page.data.quickNavItems[0].isPhoto).toBe(true);
    expect(page.data.quickNavItems[1].icon).toContain('cat-vegetable.svg');

    page.onCategoryIconError({ currentTarget: { dataset: { id: 9 } } });
    expect(page.data.quickNavItems[0].icon).toContain('cat-fruit.svg');
    expect(page.data.quickNavItems[0].isPhoto).toBe(false);
    request.mockRestore();
  });

  test('后台没有分类时不展示虚构的分类', () => {
    const request = jest.spyOn(getApp(), 'request').mockImplementation(options => {
      options.success({ data: { categories: [] } });
    });
    page.loadCategories();
    expect(page.data.quickNavItems.map(item => item.name)).toEqual(['更多分类']);
    request.mockRestore();
  });
});
