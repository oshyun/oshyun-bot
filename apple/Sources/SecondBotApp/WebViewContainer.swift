import SecondBotCore
import SwiftUI
import WebKit
#if canImport(AppKit)
import AppKit
#elseif canImport(UIKit)
import UIKit
#endif

private final class ScriptMessageProxy: NSObject, WKScriptMessageHandler {
    weak var model: AppStateModel?

    init(model: AppStateModel) {
        self.model = model
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let dict = message.body as? [String: Any],
              let command = BridgeCommand.parse(from: dict) else {
            return
        }
        Task { @MainActor [weak model] in
            model?.handleBridgeCommand(command)
        }
    }
}

final class WebViewCoordinator: NSObject, WKNavigationDelegate, WKUIDelegate {
    var model: AppStateModel
    var lastReloadToken: UUID
    var lastEvalID: UUID?

    init(model: AppStateModel) {
        self.model = model
        self.lastReloadToken = model.reloadToken
        self.lastEvalID = model.evalJSRequest?.id
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        Task { @MainActor [weak model] in
            model?.onPageFinished(url: webView.url)
        }
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        handleError(error)
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        handleError(error)
    }

    private func handleError(_ error: Error) {
        if (error as NSError).code == NSURLErrorCancelled { return }
        Task { @MainActor [weak model] in
            model?.isLoading = false
            model?.hasError = true
            model?.errorMessage = error.localizedDescription
        }
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        guard let url = navigationAction.request.url else {
            decisionHandler(.allow)
            return
        }
        if url.scheme?.lowercased() == AppConstants.urlScheme {
            Task { @MainActor [weak model] in
                model?.handleDeepLink(url)
            }
            decisionHandler(.cancel)
            return
        }
        if navigationAction.targetFrame?.isMainFrame == true,
           !ServerEndpoint.isSameHost(url: url, baseURL: model.serverURL),
           url.scheme == "http" || url.scheme == "https" {
            #if canImport(AppKit)
            NSWorkspace.shared.open(url)
            #elseif canImport(UIKit)
            UIApplication.shared.open(url)
            #endif
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(
        _ webView: WKWebView,
        requestMediaCapturePermissionFor origin: WKSecurityOrigin,
        initiatedByFrame frame: WKFrameInfo,
        type: WKMediaCaptureType,
        decisionHandler: @escaping (WKPermissionDecision) -> Void
    ) {
        decisionHandler(.grant)
    }

    func sync(webView: WKWebView) {
        if let navURL = model.pendingNavigationURL {
            model.pendingNavigationURL = nil
            webView.load(URLRequest(url: navURL))
        }
        if model.reloadToken != lastReloadToken {
            lastReloadToken = model.reloadToken
            webView.load(URLRequest(url: webView.url ?? model.startURL))
        }
        if let req = model.evalJSRequest, req.id != lastEvalID {
            lastEvalID = req.id
            webView.evaluateJavaScript(req.script, completionHandler: nil)
        }
    }
}

@MainActor
func makeWebView(model: AppStateModel, coordinator: WebViewCoordinator) -> WKWebView {
    let controller = WKUserContentController()
    let script = WKUserScript(
        source: BridgeJavaScript.bootstrapScript,
        injectionTime: .atDocumentStart,
        forMainFrameOnly: false
    )
    controller.addUserScript(script)
    controller.add(ScriptMessageProxy(model: model), name: BridgeJavaScript.messageHandlerName)

    let config = WKWebViewConfiguration()
    config.userContentController = controller
    config.websiteDataStore = .default()
    #if os(iOS)
    config.allowsInlineMediaPlayback = true
    config.mediaTypesRequiringUserActionForPlayback = []
    #endif

    let webView = WKWebView(frame: .zero, configuration: config)
    webView.customUserAgent = "OshyunAppleApp/1.0"
    webView.navigationDelegate = coordinator
    webView.uiDelegate = coordinator
    webView.load(URLRequest(url: model.startURL))
    return webView
}

#if os(macOS)
struct WebViewContainer: NSViewRepresentable {
    @ObservedObject var model: AppStateModel

    func makeCoordinator() -> WebViewCoordinator {
        WebViewCoordinator(model: model)
    }

    func makeNSView(context: Context) -> WKWebView {
        makeWebView(model: model, coordinator: context.coordinator)
    }

    func updateNSView(_ nsView: WKWebView, context: Context) {
        context.coordinator.model = model
        context.coordinator.sync(webView: nsView)
    }
}
#elseif os(iOS)
struct WebViewContainer: UIViewRepresentable {
    @ObservedObject var model: AppStateModel

    func makeCoordinator() -> WebViewCoordinator {
        WebViewCoordinator(model: model)
    }

    func makeUIView(context: Context) -> WKWebView {
        let webView = makeWebView(model: model, coordinator: context.coordinator)
        webView.scrollView.keyboardDismissMode = .interactive
        return webView
    }

    func updateUIView(_ uiView: WKWebView, context: Context) {
        context.coordinator.model = model
        context.coordinator.sync(webView: uiView)
    }
}
#endif
