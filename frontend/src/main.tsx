import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { StrictMode } from "react"
import { createRoot } from "react-dom/client"
import { BrowserRouter } from "react-router"

// First, so Amplify is configured (and a Google callback captured) before anything else runs
import "@/lib/auth"
import "./index.css"
import App from "./App.tsx"
import { AuthProvider } from "@/components/auth-provider"
import { ThemeProvider } from "@/components/theme-provider.tsx"
import { ApiError } from "@/lib/api"
import { Analytics, type BeforeSend } from "@vercel/analytics/react"

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      // Retry network and server errors only -- a 401 or 404 won't fix itself
      retry: (failureCount, error) =>
        !(error instanceof ApiError && error.status < 500) && failureCount < 3,
    },
  },
})

// Page views for Vercel's analytics, by kind of page: IDs become placeholders (every project counts as one page), and
// the query is dropped -- it's only the open scene and shot, or a sign-in code that shouldn't leave the browser. A
// switch of shot changes only the query, so it isn't counted as a new page.
let lastPage: string | null = null
const pageOnly: BeforeSend = (event) => {
  const url = new URL(event.url)
  url.search = ""
  url.pathname = url.pathname
    .replace(/^\/projects\/[^/]+/, "/projects/[project]")
    .replace(/^(\/projects\/\[project\]\/[^/]+)\/[^/]+/, "$1/[entry]")
  const page = url.toString()
  if (event.type === "pageview") {
    if (page === lastPage) {
      return null
    }
    lastPage = page
  }
  return { ...event, url: page }
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Analytics beforeSend={pageOnly} />
    <ThemeProvider>
      <QueryClientProvider client={queryClient}>
        <AuthProvider>
          <BrowserRouter>
            <App />
          </BrowserRouter>
        </AuthProvider>
      </QueryClientProvider>
    </ThemeProvider>
  </StrictMode>
)
