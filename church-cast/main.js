import { createRequire } from 'node:module'

const require = createRequire(import.meta.url)
const { app, BrowserWindow, screen } = require('electron')

const CONTROLLER_URL = 'http://localhost:5173'
const AUDIENCE_URL = 'http://localhost:5173/#/audience'

let controllerWindow = null
let audienceWindow = null
let audienceDisplayId = null

function loadWindow(window, url) {
  void window.loadURL(url).catch((error) => {
    console.error(`Failed to load ${url}:`, error)
  })
}

function createControllerWindow() {
  if (controllerWindow && !controllerWindow.isDestroyed()) {
    return
  }

  const window = new BrowserWindow({
    width: 1200,
    height: 800,
    webPreferences: {
      nodeIntegration: true,
      contextIsolation: false,
    },
  })

  controllerWindow = window
  window.on('closed', () => {
    if (controllerWindow === window) {
      controllerWindow = null
    }

    closeAudienceWindow()
  })

  loadWindow(window, CONTROLLER_URL)
}

function closeAudienceWindow() {
  const window = audienceWindow
  audienceWindow = null
  audienceDisplayId = null

  if (window && !window.isDestroyed()) {
    window.destroy()
  }
}

function getSecondaryDisplay() {
  const primaryDisplayId = screen.getPrimaryDisplay().id
  return screen.getAllDisplays().find((display) => display.id !== primaryDisplayId)
}

function syncAudienceWindow() {
  if (!controllerWindow || controllerWindow.isDestroyed()) {
    closeAudienceWindow()
    return
  }

  const display = getSecondaryDisplay()
  if (!display) {
    closeAudienceWindow()
    return
  }

  if (
    audienceWindow &&
    !audienceWindow.isDestroyed() &&
    audienceDisplayId === display.id
  ) {
    audienceWindow.setBounds(display.bounds)
    if (!audienceWindow.isFullScreen()) {
      audienceWindow.setFullScreen(true)
    }
    return
  }

  closeAudienceWindow()

  const window = new BrowserWindow({
    x: display.bounds.x,
    y: display.bounds.y,
    width: display.bounds.width,
    height: display.bounds.height,
    frame: false,
    fullscreen: true,
    autoHideMenuBar: true,
    webPreferences: {
      nodeIntegration: true,
      contextIsolation: false,
    },
  })

  audienceWindow = window
  audienceDisplayId = display.id
  window.on('closed', () => {
    if (audienceWindow === window) {
      audienceWindow = null
      audienceDisplayId = null
    }
  })

  loadWindow(window, AUDIENCE_URL)
}

app.whenReady().then(() => {
  createControllerWindow()
  syncAudienceWindow()

  screen.on('display-added', syncAudienceWindow)
  screen.on('display-removed', syncAudienceWindow)
  screen.on('display-metrics-changed', syncAudienceWindow)

  app.on('activate', () => {
    createControllerWindow()
    syncAudienceWindow()
  })
}).catch((error) => {
  console.error('Failed to initialize the application:', error)
  app.exit(1)
})

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit()
  }
})
