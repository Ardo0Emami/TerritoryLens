import { useQuery } from '@tanstack/react-query'
import { api, unwrap } from '../api/client'

export const useMe = () => useQuery({ queryKey: ['me'], queryFn: () => unwrap(api.GET('/v1/me')) })
