"""Muv-Luv 少女庭园 迷宫自动探索 Bot。

分层：

  core    Win32 底层：窗口定位、截图、输入注入、Steam 启动
  vision  画面理解：取色、连通域、OCR、页面状态识别
  bot     业务逻辑：启动推进、自动循环、弹窗清理、调装购买
  gui     PyQt6 控制台
"""
