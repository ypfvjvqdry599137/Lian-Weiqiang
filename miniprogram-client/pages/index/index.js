const app = getApp();
const { HOME_TITLE, SHARE_COVER, showPublicShareMenu } = require('../../utils/share');
const DEFAULT_HOME_BANNER = 'https://xianpeiju.site/admin-panel/images/home-default.jpg';
const DEFAULT_QUICK_NAV = [
  { id: 1, name: '新鲜蔬菜', icon: '/images/icons/cat-vegetable.svg', bg: '#ffffff', isPhoto: false },
  { id: 2, name: '时令水果', icon: '/images/icons/cat-fruit.svg', bg: '#ffffff', isPhoto: false },
  { id: 3, name: '肉禽蛋奶', icon: '/images/icons/cat-meat.svg', bg: '#ffffff', isPhoto: false },
  { id: 4, name: '海鲜水产', icon: '/images/icons/cat-seafood.svg', bg: '#ffffff', isPhoto: false },
  { id: 5, name: '粮油调味', icon: '/images/icons/cat-grain.svg', bg: '#ffffff', isPhoto: false },
  { id: 0, name: '更多分类', icon: '/images/icons/cat-more.svg', bg: '#ffffff', isPhoto: false, isMore: true }
];

function fallbackCategoryIcon(name) {
  const value = String(name || '');
  if (/蔬菜|青菜/.test(value)) return '/images/icons/cat-vegetable.svg';
  if (/水果/.test(value)) return '/images/icons/cat-fruit.svg';
  if (/肉|禽|蛋|奶/.test(value)) return '/images/icons/cat-meat.svg';
  if (/海鲜|水产|鱼|虾/.test(value)) return '/images/icons/cat-seafood.svg';
  if (/粮|油|调味/.test(value)) return '/images/icons/cat-grain.svg';
  return '/images/icons/cat-more.svg';
}


Page({
  data: {
    products: [],
    flashProducts: [],
    homeFlashProducts: [],
    loading: false,
    cartCount: 0,
    cartTotalPrice: '0.00',
    selectedAddress: null,
    searchKeyword: '',
    searchFocused: false,
    displayProducts: [],
    bannerUrl: DEFAULT_HOME_BANNER,
    announcement: '',
    quickNavItems: DEFAULT_QUICK_NAV
  },

  onLoad() {
    this.loadProducts();
    // 从全局状态中读取保存的地址
    if (app.globalData.selectedAddress) {
      this.setData({ selectedAddress: app.globalData.selectedAddress });
    } else {
      this.setData({ selectedAddress: null });
    }
    // 尝试加载地址列表
    this.loadAddresses();
  },

  loadHomeContent() {
    app.request({
      url: '/client/home-content',
      success: (res) => {
        const content = res.data || {};
        this.setData({
          bannerUrl: content.banner_url || DEFAULT_HOME_BANNER,
          announcement: content.announcement || ''
        });
      }
    });
  },

  onBannerImageError() {
    if (this.data.bannerUrl !== DEFAULT_HOME_BANNER) {
      this.setData({ bannerUrl: DEFAULT_HOME_BANNER });
    }
  },

  onShow() {
    showPublicShareMenu();
    // 页面显示时刷新购物车数据
    app.updateCartCount((info) => {
      this.setData({ cartCount: info.count, cartTotalPrice: info.totalPrice });
    });
    this.loadHomeContent();
    this.loadCategories();
    // 更新地址信息
    if (app.globalData.selectedAddress) {
      this.setData({ selectedAddress: app.globalData.selectedAddress });
    } else {
      this.setData({ selectedAddress: null });
    }
  },

  // 加载地址列表
  loadAddresses() {
    app.request({
      url: '/client/addresses',
      success: (res) => {
        const addresses = res.data && res.data.addresses;
        if (Array.isArray(addresses) && addresses.length > 0) {
          const current = app.globalData.selectedAddress;
          const address = (current && addresses.find(a => String(a.id) === String(current.id))) ||
            addresses.find(a => a.is_default) || addresses[0];
          app.globalData.selectedAddress = address;
          this.setData({ selectedAddress: address });
        } else if (Array.isArray(addresses)) {
          app.globalData.selectedAddress = null;
          this.setData({ selectedAddress: null });
        }
      }
    });
  },

  // 分类名称、顺序和图片均来自后台；未上传图片时使用本地图标。
  loadCategories() {
    app.request({
      url: '/client/categories',
      success: (res) => {
        const categories = res.data && Array.isArray(res.data.categories)
          ? res.data.categories
          : [];

        const moreItem = DEFAULT_QUICK_NAV[5];
        const quickNavItems = categories.map((category) => {
          const iconUrl = String(category.icon || '');
          const isPhoto = /^https:\/\//.test(iconUrl);
          return {
            id: category.id,
            name: category.name,
            icon: isPhoto ? iconUrl : fallbackCategoryIcon(category.name),
            bg: '#ffffff',
            isPhoto,
            isMore: false
          };
        });
        quickNavItems.push(moreItem);

        this.setData({ quickNavItems });
      }
    });
  },
  onCategoryIconError(e) {
    const categoryId = Number(e.currentTarget.dataset.id);
    const quickNavItems = this.data.quickNavItems.map((item) =>
      item.id === categoryId && !item.isMore
        ? { ...item, icon: fallbackCategoryIcon(item.name), isPhoto: false }
        : item);
    this.setData({ quickNavItems });
  },
  goToSelectAddress() {
    const selectedId = this.data.selectedAddress ? this.data.selectedAddress.id : '';
    wx.navigateTo({
      url: `/pages/address/address?canSelect=true&selectedId=${selectedId}`
    });
  },

  loadProducts() {
    this.setData({ loading: true });
    app.request({
      url: '/client/products',
      success: (res) => {
        if (res.data && res.data.products) {
          const products = res.data.products;
          const flashProducts = products.filter(product => product.flash_active);
          const displayProducts = this.filterProducts(products, this.data.searchKeyword);
          this.setData({
            products: products,
            flashProducts: flashProducts,
            homeFlashProducts: flashProducts.slice(0, 3),
            displayProducts: displayProducts
          });
        }
        this.setData({ loading: false });
      },
      fail: () => {
        this.setData({ loading: false });
      }
    });
  },

  filterProducts(products, keyword) {
    const sourceProducts = Array.isArray(products) ? products : [];
    const normalizedKeyword = (keyword || '').trim().toLowerCase();

    if (!normalizedKeyword) {
      return sourceProducts.filter(product => !product.flash_active).slice(0, 20);
    }

    return sourceProducts.filter((product) => {
      const fields = [product.name, product.description, product.category_name];
      return fields.some((field) => String(field || '').toLowerCase().includes(normalizedKeyword));
    });
  },

  updateSearchResults(keyword) {
    const searchKeyword = (keyword || '').trim();
    const displayProducts = this.filterProducts(this.data.products, searchKeyword);
    this.setData({
      searchKeyword,
      displayProducts
    });
  },

  onProductImageError(e) {
    const id = Number(e.currentTarget.dataset.id);
    const failedUrl = e.currentTarget.dataset.imageUrl;
    const markFailed = products => products.map(product =>
      product.id === id ? {
        ...product,
        imageError: true,
        imageUnavailable: failedUrl === product.image_url
      } : product);
    this.setData({
      products: markFailed(this.data.products),
      flashProducts: markFailed(this.data.flashProducts),
      homeFlashProducts: markFailed(this.data.homeFlashProducts),
      displayProducts: markFailed(this.data.displayProducts)
    });
  },

  focusSearch() {
    this.setData({ searchFocused: true });
  },

  onSearchInput(e) {
    this.updateSearchResults(e.detail.value);
  },

  onSearchConfirm(e) {
    const keyword = e.detail && e.detail.value ? e.detail.value : '';
    if (!keyword.trim()) {
      wx.showToast({
        title: '请输入搜索关键词',
        icon: 'none'
      });
      return;
    }

    this.updateSearchResults(keyword);
    this.setData({ searchFocused: false });
  },

  onSearchBlur() {
    this.setData({ searchFocused: false });
  },

  goToIndex(e) {
    // 已经在首页了，不需要跳转
  },

  goToCategory(e) {
    const dataset = e && e.currentTarget ? e.currentTarget.dataset || {} : {};
    const categoryId = Number(dataset.id);
    const isMore = dataset.more === true || dataset.more === 'true';
    const query = !isMore && Number.isSafeInteger(categoryId) && categoryId > 0
      ? `?categoryId=${categoryId}`
      : '';
    wx.redirectTo({
      url: `/pages/category/category${query}`
    });
  },

  goToFlashSales() {
    wx.navigateTo({ url: '/pages/category/category?flashOnly=1' });
  },

  goToCart(e) {
    wx.redirectTo({
      url: '/pages/cart/cart'
    });
  },

  goToOrders(e) {
    wx.redirectTo({
      url: '/pages/orders/orders'
    });
  },

  goToDetail(e) {
    const productId = e.currentTarget.dataset.id;
    wx.navigateTo({
      url: `/pages/product/product?id=${productId}`
    });
  },

  addToCart(e) {
    const productId = e.currentTarget.dataset.id;
    const hasProcessing = e.currentTarget.dataset.hasProcessing === true || e.currentTarget.dataset.hasProcessing === 'true';

    if (hasProcessing) {
      wx.navigateTo({
        url: '/pages/product/product?id=' + productId
      });
      return;
    }

    app.request({
      url: '/client/cart',
      method: 'POST',
      data: {
        product_id: productId,
        quantity: 1
      },
      success: (res) => {
        wx.showToast({
          title: '已加入购物车',
          icon: 'success'
        });
        app.updateCartCount((info) => {
          this.setData({ cartCount: info.count, cartTotalPrice: info.totalPrice });
        });
      }
    });
  },

  goToCheckout() {
    wx.navigateTo({
      url: '/pages/confirm-order/confirm-order'
    });
  },

  onShareAppMessage() {
    return {
      title: HOME_TITLE,
      path: '/pages/index/index',
      imageUrl: SHARE_COVER
    };
  },

  onShareTimeline() {
    return {
      title: HOME_TITLE,
      imageUrl: SHARE_COVER
    };
  }
})
