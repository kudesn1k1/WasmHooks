import { useIsMutating, useMutation } from '@tanstack/react-query';

import { checkoutSchema, type CheckoutRequest } from '@/entities/shop';
import { apiRequest } from '@/shared/api';

const checkoutKey = (shopId: string) => ['shop', shopId, 'checkout'];

export function useIsCheckingOut(shopId: string) {
	return useIsMutating({ mutationKey: checkoutKey(shopId), exact: true }) > 0;
}

export function useCheckout(shopId: string) {
	return useMutation({
		mutationKey: checkoutKey(shopId),
		mutationFn: (body: CheckoutRequest) =>
			apiRequest(`/shops/${encodeURIComponent(shopId)}/checkout`, {
				method: 'POST',
				schema: checkoutSchema,
				service: 'shop',
				body,
			}),
	});
}
