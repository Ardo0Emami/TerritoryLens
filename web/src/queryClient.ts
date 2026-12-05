import { QueryCache, QueryClient } from '@tanstack/react-query'
import { ApiError } from './api/client'

export const queryClient = new QueryClient({
  queryCache: new QueryCache({
    // A 401 on `me` is the signed-out answer and must stay put so the picker renders (clearing it loops).
    // A 401 elsewhere means the session ended: re-ask `me`, which then fails and shows sign-in.
    onError: (e, q) => e instanceof ApiError && e.status === 401 && q.queryKey[0] !== 'me' && void queryClient.invalidateQueries({ queryKey: ['me'] }),
  }),
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      refetchOnWindowFocus: false,
      // 4xx is an answer, not a fault; network/5xx reads retry twice.
      retry: (n, e) => !(e instanceof ApiError && e.status < 500) && n < 2,
    },
  },
})
