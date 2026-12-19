module.exports = {
  presets: ["@vue/cli-plugin-babel/preset"],
  // @w3c/webmcp-polyfill 用了 class private fields/methods；preset-env 按目标浏览器
  // 不会默认转换，导致 babel-loader 直接解析失败。插件随 @vue/cli-plugin-babel 安装。
  plugins: [
    "@babel/plugin-transform-class-properties",
    "@babel/plugin-transform-private-methods",
    "@babel/plugin-transform-private-property-in-object",
  ],
};
