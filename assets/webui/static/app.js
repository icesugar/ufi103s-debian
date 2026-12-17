"use strict";

const ui = {
  loginView: document.getElementById("login-view"),
  appView: document.getElementById("app-view"),
  loginForm: document.getElementById("login-form"),
  loginPassword: document.getElementById("login-password"),
  loginError: document.getElementById("login-error"),
  loginSubmit: document.getElementById("login-submit"),
  logoutButton: document.getElementById("logout-button"),
  refreshButton: document.getElementById("refresh-button"),
  globalError: document.getElementById("global-error"),
  modeBadge: document.getElementById("mode-badge"),
  modeButtons: [...document.querySelectorAll(".mode-option")],
  modeDialog: document.getElementById("mode-dialog"),
  modeConfirmForm: document.getElementById("mode-confirm-form"),
  modeDialogCopy: document.getElementById("mode-dialog-copy"),
  modeDialogError: document.getElementById("mode-dialog-error"),
  modeConfirmButton: document.getElementById("mode-confirm-button"),
  modeCancelButton: document.getElementById("mode-cancel-button"),
  wifiBadge: document.getElementById("wifi-badge"),
  scanButton: document.getElementById("scan-button"),
  networkList: document.getElementById("network-list"),
  networkEmpty: document.getElementById("network-empty"),
  networkTemplate: document.getElementById("network-template"),
  wifiForm: document.getElementById("wifi-connect-form"),
  wifiError: document.getElementById("wifi-error"),
  wifiPasswordField: document.getElementById("wifi-password-field"),
  wifiPassword: document.getElementById("wifi-password"),
  selectedWifiName: document.getElementById("selected-wifi-name"),
  selectedWifiSecurity: document.getElementById("selected-wifi-security"),
  connectButton: document.getElementById("connect-button"),
  passwordDialog: document.getElementById("password-dialog"),
  passwordForm: document.getElementById("password-form"),
  passwordError: document.getElementById("password-error"),
  currentPassword: document.getElementById("current-password"),
  newPassword: document.getElementById("new-password"),
  confirmPassword: document.getElementById("confirm-password"),
  passwordSubmitButton: document.getElementById("password-submit-button"),
  passwordCancelButton: document.getElementById("password-cancel-button"),
  openPasswordButton: document.getElementById("open-password-button"),
  toast: document.getElementById("toast"),
  lastUpdated: document.getElementById("last-updated"),
  summaryMode: document.getElementById("summary-mode"),
  summaryWifi: document.getElementById("summary-wifi"),
  summaryIp: document.getElementById("summary-ip"),
  currentWifiName: document.getElementById("current-wifi-name"),
  currentWifiType: document.getElementById("current-wifi-type"),
  wifiDevice: document.getElementById("wifi-device"),
  wifiIpv4: document.getElementById("wifi-ipv4"),
  modemState: document.getElementById("modem-state"),
};

const state = {
  csrfToken: null,
  status: null,
  selectedNetwork: null,
  pendingMode: null,
  modeTrigger: null,
  toastTimer: null,
  pollTimer: null,
  refreshing: false,
};

class ApiRequestError extends Error {
  constructor(message, status, code) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function apiRequest(path, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set("Accept", "application/json");
  if (options.body !== undefined) {
    headers.set("Content-Type", "application/json");
  }
  if (state.csrfToken && options.csrf !== false) {
    headers.set("X-CSRF-Token", state.csrfToken);
  }

  let response;
  try {
    response = await fetch(path, {
      method: options.method || "GET",
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      credentials: "same-origin",
      cache: "no-store",
    });
  } catch (_networkError) {
    throw new ApiRequestError("无法连接设备，请检查网络后重试", 0, "network_error");
  }

  let payload = {};
  try {
    payload = await response.json();
  } catch (_parseError) {
    payload = {};
  }
  if (!response.ok) {
    const error = new ApiRequestError(
      payload.error || `请求失败（${response.status}）`,
      response.status,
      payload.code || "request_failed",
    );
    if (error.code === "authentication_required") {
      showLogin();
    }
    throw error;
  }
  return payload;
}

function showLogin() {
  state.csrfToken = null;
  state.status = null;
  state.selectedNetwork = null;
  stopPolling();
  if (ui.modeDialog.open) {
    ui.modeDialog.close();
  }
  if (ui.passwordDialog.open) {
    ui.passwordDialog.close();
  }
  ui.appView.hidden = true;
  ui.loginView.hidden = false;
  ui.loginPassword.value = "";
  resetPasswordVisibility(ui.loginForm);
  window.setTimeout(() => ui.loginPassword.focus(), 0);
}

function showApp() {
  ui.loginView.hidden = true;
  ui.appView.hidden = false;
  startPolling();
}

function showMessage(element, message) {
  element.textContent = message;
  element.hidden = !message;
  if (message) {
    element.focus?.();
  }
}

function showToast(message, isError = false) {
  window.clearTimeout(state.toastTimer);
  ui.toast.textContent = message;
  ui.toast.classList.toggle("toast--error", isError);
  ui.toast.hidden = false;
  state.toastTimer = window.setTimeout(() => {
    ui.toast.hidden = true;
  }, 4200);
}

function setButtonBusy(button, busy) {
  button.disabled = busy;
  button.setAttribute("aria-busy", String(busy));
}

function modeDetails(mode) {
  if (mode === "cellular") {
    return {
      label: "蜂窝上网",
      badge: "ModemManager 运行中",
      badgeClass: "status-badge--positive",
      confirm: "将停止正在运行的 vocat.service（若存在），然后恢复并启动 ModemManager。VoCat 占用串口时切换可能失败。",
    };
  }
  if (mode === "sms_forwarding") {
    return {
      label: "短信转发",
      badge: "串口已释放",
      badgeClass: "status-badge--positive",
      confirm: "将停止并屏蔽 ModemManager，蜂窝数据上网会中断；AT/QMI 串口将释放给 VoCat。USB 与 Wi-Fi 管理不受影响。",
    };
  }
  return {
    label: "状态未知",
    badge: "服务状态不一致",
    badgeClass: "status-badge--warning",
    confirm: "",
  };
}

function renderStatus(status) {
  state.status = status;
  const mode = modeDetails(status.mode);
  ui.summaryMode.textContent = mode.label;
  ui.modeBadge.textContent = mode.badge;
  setBadgeClass(ui.modeBadge, mode.badgeClass);
  ui.modeButtons.forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.mode === status.mode));
  });

  renderWifiStatus(status.wifi);
  renderUnitDetails(status);
  ui.lastUpdated.textContent = `更新于 ${new Intl.DateTimeFormat("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).format(new Date())}`;
  showMessage(ui.globalError, "");
}

function setBadgeClass(element, className) {
  element.classList.remove("status-badge--positive", "status-badge--warning", "status-badge--neutral");
  element.classList.add(className || "status-badge--neutral");
}

function renderWifiStatus(wifi) {
  const typeLabel = wifi.connection_type === "hotspot"
    ? "内置热点"
    : wifi.connection_type === "client" ? "外部路由器" : "尚未连接";
  const displayName = wifi.ssid || (wifi.connected ? "NetworkManager 配置" : "尚未连接");
  const addresses = wifi.ipv4_addresses || [];

  ui.currentWifiName.textContent = displayName;
  ui.currentWifiType.textContent = wifi.connected ? typeLabel : "未建立 Wi-Fi 连接";
  ui.wifiBadge.textContent = wifi.connected ? typeLabel : "未连接";
  setBadgeClass(ui.wifiBadge, wifi.connected ? "status-badge--positive" : "status-badge--neutral");
  ui.summaryWifi.textContent = wifi.connected ? `${typeLabel} · ${displayName}` : "未连接";
  ui.summaryIp.textContent = addresses[0] || "无 IPv4 地址";
  ui.wifiDevice.textContent = wifi.device || "未发现";
  ui.wifiIpv4.textContent = addresses.join(", ") || "—";
  renderNetworks(wifi.networks || [], wifi.error || "");
}

function renderUnitDetails(status) {
  const modem = status.modemmanager;
  if (modem.active_state === "active") {
    ui.modemState.textContent = "运行中";
  } else if (modem.unit_file_state.startsWith("masked")) {
    ui.modemState.textContent = "已屏蔽";
  } else {
    ui.modemState.textContent = modem.active_state || "未知";
  }
}

function renderNetworks(networks, errorMessage) {
  ui.networkList.replaceChildren();
  if (!networks.length) {
    ui.networkList.hidden = true;
    ui.networkEmpty.hidden = false;
    ui.networkEmpty.querySelector("strong").textContent = errorMessage ? "无法读取网络列表" : "没有发现可用网络";
    ui.networkEmpty.querySelector("span").textContent = errorMessage || "点击“重新扫描”再次获取路由器列表。";
    return;
  }

  ui.networkEmpty.hidden = true;
  ui.networkList.hidden = false;
  networks.forEach((network) => {
    ui.networkList.append(createNetworkOption(network));
  });
}

function createNetworkOption(network) {
  const fragment = ui.networkTemplate.content.cloneNode(true);
  const button = fragment.querySelector(".network-option");
  const signalLevel = Math.max(1, Math.min(4, Math.ceil(network.signal / 25)));
  button.dataset.ssid = network.ssid;
  button.disabled = !network.supported;
  button.classList.add(`signal-${signalLevel}`);
  button.classList.toggle("is-selected", state.selectedNetwork?.ssid === network.ssid);
  button.setAttribute("aria-checked", String(state.selectedNetwork?.ssid === network.ssid));
  button.setAttribute(
    "aria-label",
    `${network.ssid}，${network.security}，信号 ${network.signal}%${network.supported ? "" : "，当前页面暂不支持此安全类型"}`,
  );
  fragment.querySelector(".network-ssid").textContent = network.ssid;
  fragment.querySelector(".network-security").textContent = network.supported
    ? network.security
    : `${network.security} · 暂不支持`;
  fragment.querySelector(".signal-value").textContent = `${network.signal}%`;
  button.addEventListener("click", () => selectNetwork(network));
  return fragment;
}

function selectNetwork(network) {
  state.selectedNetwork = network;
  ui.networkList.querySelectorAll(".network-option").forEach((button) => {
    const selected = button.dataset.ssid === network.ssid;
    button.classList.toggle("is-selected", selected);
    button.setAttribute("aria-checked", String(selected));
  });
  ui.selectedWifiName.textContent = network.ssid;
  ui.selectedWifiSecurity.textContent = network.security;
  ui.connectButton.disabled = false;
  const openNetwork = network.security === "开放";
  ui.wifiPasswordField.hidden = openNetwork;
  ui.wifiPassword.value = "";
  resetPasswordVisibility(ui.wifiForm);
  ui.wifiPassword.required = !openNetwork;
  showMessage(ui.wifiError, "");
}

async function refreshStatus() {
  if (state.refreshing) {
    return;
  }
  state.refreshing = true;
  try {
    const payload = await apiRequest("/api/status");
    renderStatus(payload.status);
  } catch (error) {
    if (error.code !== "authentication_required") {
      showMessage(ui.globalError, error.message);
    }
  } finally {
    state.refreshing = false;
  }
}

async function scanWifi(announce = true) {
  setButtonBusy(ui.scanButton, true);
  ui.refreshButton.disabled = true;
  try {
    const payload = await apiRequest("/api/wifi/scan", { method: "POST", body: {} });
    renderNetworks(payload.wifi.networks || [], "");
    if (announce) {
      showToast(`已读取 ${payload.wifi.networks.length} 个 Wi-Fi 网络`);
    }
  } catch (error) {
    if (error.code !== "authentication_required") {
      renderNetworks([], error.message);
      if (announce) {
        showToast(error.message, true);
      }
    }
  } finally {
    setButtonBusy(ui.scanButton, false);
    ui.refreshButton.disabled = false;
  }
}

function openModeConfirmation(mode, trigger) {
  if (state.status?.mode === mode) {
    showToast(`当前已经是${modeDetails(mode).label}模式`);
    return;
  }
  state.pendingMode = mode;
  state.modeTrigger = trigger;
  const details = modeDetails(mode);
  document.getElementById("mode-dialog-title").textContent = `切换到${details.label}？`;
  ui.modeDialogCopy.textContent = details.confirm;
  showMessage(ui.modeDialogError, "");
  ui.modeDialog.showModal();
}

function resetModeConfirmation() {
  const trigger = state.modeTrigger;
  state.pendingMode = null;
  state.modeTrigger = null;
  if (!trigger?.isConnected || ui.appView.hidden) {
    return;
  }
  // 取消或按 Esc 关闭后，把键盘焦点还给触发确认框的模式按钮。
  window.requestAnimationFrame(() => {
    if (!ui.modeDialog.open && !ui.appView.hidden) {
      trigger.focus();
    }
  });
}

async function confirmModeChange(event) {
  event.preventDefault();
  if (!state.pendingMode) {
    return;
  }
  const targetMode = state.pendingMode;
  const targetLabel = modeDetails(targetMode).label;
  showMessage(ui.modeDialogError, "");
  setButtonBusy(ui.modeConfirmButton, true);
  try {
    const payload = await apiRequest("/api/mode", {
      method: "POST",
      body: { mode: targetMode },
    });
    renderStatus(payload.status);
    ui.modeDialog.close();
    showToast(`已切换为${targetLabel}模式`);
  } catch (error) {
    if (error.code !== "authentication_required") {
      showMessage(ui.modeDialogError, error.message);
    }
  } finally {
    setButtonBusy(ui.modeConfirmButton, false);
  }
}

function validateWifiInput() {
  if (!state.selectedNetwork) {
    return "请先从列表选择 Wi-Fi";
  }
  const password = ui.wifiPassword.value;
  if (state.selectedNetwork.security !== "开放") {
    const isHexKey = /^[0-9a-fA-F]{64}$/.test(password);
    const byteLength = new TextEncoder().encode(password).length;
    if (!isHexKey && (byteLength < 8 || byteLength > 63)) {
      return "Wi-Fi 密码需为 8–63 个字符，或 64 位十六进制密钥";
    }
  }
  return "";
}

async function connectWifi(event) {
  event.preventDefault();
  const validationError = validateWifiInput();
  if (validationError) {
    showMessage(ui.wifiError, validationError);
    return;
  }
  showMessage(ui.wifiError, "");
  setButtonBusy(ui.connectButton, true);
  const openNetwork = state.selectedNetwork.security === "开放";
  try {
    const payload = await apiRequest("/api/wifi/connect", {
      method: "POST",
      body: {
        ssid: state.selectedNetwork.ssid,
        password: openNetwork ? "" : ui.wifiPassword.value,
      },
    });
    renderStatus(payload.status);
    ui.wifiPassword.value = "";
    showToast(payload.result.warning || `已连接到 ${state.selectedNetwork.ssid}`, Boolean(payload.result.warning));
  } catch (error) {
    if (error.code !== "authentication_required") {
      showMessage(ui.wifiError, error.message);
    }
  } finally {
    setButtonBusy(ui.connectButton, false);
  }
}

function openPasswordDialog() {
  ui.passwordForm.reset();
  resetPasswordVisibility(ui.passwordForm);
  showMessage(ui.passwordError, "");
  ui.passwordDialog.showModal();
  window.setTimeout(() => ui.currentPassword.focus(), 0);
}

async function changePassword(event) {
  event.preventDefault();
  const currentPassword = ui.currentPassword.value;
  const newPassword = ui.newPassword.value;
  if (!currentPassword || !newPassword) {
    showMessage(ui.passwordError, "请完整填写当前密码和新密码");
    return;
  }
  if (newPassword !== ui.confirmPassword.value) {
    showMessage(ui.passwordError, "两次输入的新密码不一致");
    return;
  }
  showMessage(ui.passwordError, "");
  setButtonBusy(ui.passwordSubmitButton, true);
  try {
    const payload = await apiRequest("/api/password", {
      method: "POST",
      body: { current_password: currentPassword, new_password: newPassword },
    });
    state.csrfToken = payload.csrf_token;
    ui.passwordForm.reset();
    ui.passwordDialog.close();
    showToast("WebUI 密码已修改，其他会话已退出");
  } catch (error) {
    if (error.code !== "authentication_required") {
      showMessage(ui.passwordError, error.message);
    }
  } finally {
    setButtonBusy(ui.passwordSubmitButton, false);
  }
}

async function login(event) {
  event.preventDefault();
  const password = ui.loginPassword.value;
  if (!password) {
    showMessage(ui.loginError, "请输入登录密码");
    return;
  }
  showMessage(ui.loginError, "");
  setButtonBusy(ui.loginSubmit, true);
  try {
    const payload = await apiRequest("/api/login", {
      method: "POST",
      body: { password },
      csrf: false,
    });
    state.csrfToken = payload.csrf_token;
    ui.loginPassword.value = "";
    showApp();
    await refreshStatus();
    await scanWifi(false);
  } catch (error) {
    showMessage(ui.loginError, error.message);
  } finally {
    setButtonBusy(ui.loginSubmit, false);
  }
}

async function logout() {
  setButtonBusy(ui.logoutButton, true);
  try {
    await apiRequest("/api/logout", { method: "POST", body: {} });
  } catch (_error) {
    // 即使设备连接已中断，也在本地退出当前页面。
  } finally {
    setButtonBusy(ui.logoutButton, false);
    showLogin();
  }
}

function startPolling() {
  stopPolling();
  state.pollTimer = window.setInterval(() => {
    if (document.visibilityState === "visible") {
      refreshStatus();
    }
  }, 15000);
}

function stopPolling() {
  if (state.pollTimer !== null) {
    window.clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

function bindPasswordToggle(button) {
  button.addEventListener("click", () => {
    const input = document.getElementById(button.dataset.togglePassword);
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    button.setAttribute("aria-pressed", String(show));
    button.setAttribute("aria-label", show ? "隐藏密码" : "显示密码");
  });
}

function resetPasswordVisibility(form) {
  form.querySelectorAll("[data-toggle-password]").forEach((button) => {
    const input = document.getElementById(button.dataset.togglePassword);
    input.type = "password";
    button.setAttribute("aria-pressed", "false");
    button.setAttribute("aria-label", "显示密码");
  });
}

ui.loginForm.addEventListener("submit", login);
ui.logoutButton.addEventListener("click", logout);
ui.modeButtons.forEach((button) => {
  button.addEventListener("click", () => openModeConfirmation(button.dataset.mode, button));
});
ui.modeConfirmForm.addEventListener("submit", confirmModeChange);
ui.modeCancelButton.addEventListener("click", () => ui.modeDialog.close());
ui.modeDialog.addEventListener("close", resetModeConfirmation);
ui.wifiForm.addEventListener("submit", connectWifi);
ui.scanButton.addEventListener("click", () => scanWifi(true));
ui.refreshButton.addEventListener("click", async () => {
  ui.refreshButton.disabled = true;
  await refreshStatus();
  await scanWifi(false);
  ui.refreshButton.disabled = false;
});
ui.openPasswordButton.addEventListener("click", openPasswordDialog);
ui.passwordForm.addEventListener("submit", changePassword);
ui.passwordCancelButton.addEventListener("click", () => ui.passwordDialog.close());
document.querySelectorAll("[data-toggle-password]").forEach(bindPasswordToggle);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && state.csrfToken) {
    refreshStatus();
  }
});

async function initialize() {
  try {
    const payload = await apiRequest("/api/session", { csrf: false });
    if (!payload.authenticated) {
      showLogin();
      return;
    }
    state.csrfToken = payload.csrf_token;
    showApp();
    await refreshStatus();
    await scanWifi(false);
  } catch (error) {
    showLogin();
    showMessage(ui.loginError, error.message);
  }
}

initialize();
