import { useCallback, useEffect, useState } from "react";
import { ChatPage } from "./pages/ChatPage";
import { HomePage } from "./pages/HomePage";
import { OpsPage } from "./pages/OpsPage";

export function App() {
  const [path, setPath] = useState<string>(() => window.location.pathname);

  useEffect(() => {
    function handlePop() {
      setPath(window.location.pathname);
    }
    window.addEventListener("popstate", handlePop);
    return () => window.removeEventListener("popstate", handlePop);
  }, []);

  const navigate = useCallback((nextPath: string) => {
    if (window.location.pathname !== nextPath) {
      window.history.pushState({}, "", nextPath);
    }
    setPath(nextPath);
  }, []);

  if (path.startsWith("/chat")) {
    return <ChatPage onNavigate={navigate} />;
  }
  if (path.startsWith("/ops")) {
    return <OpsPage onNavigate={navigate} />;
  }
  return <HomePage onNavigate={navigate} />;
}
