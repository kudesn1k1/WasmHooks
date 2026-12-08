import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ShopCartProvider } from '@/features/shop-cart';
import { problem } from '@/mocks/http';
import { server } from '@/mocks/node';
import { shopUrl } from '@/mocks/shop';
import { getToken } from '@/shared/api';
import { renderWithQuery } from '@/shared/lib/test-utils';
import { StorefrontCartPage } from '@/views/storefront-cart';
import { StorefrontShopPage } from '@/views/storefront-shop';

import { StorefrontCatalogPage } from './storefront-catalog-page';

function renderStorefront(shopId = 'merchant-a') {
	return renderWithQuery(
		<ShopCartProvider><StorefrontShopPage shopId={shopId} /></ShopCartProvider>,
	);
}

describe('storefront', () => {
	afterEach(() => vi.restoreAllMocks());

	it('lists the shops with links to their storefronts and retries a failed load', async () => {
		const user = userEvent.setup();
		server.use(http.get(shopUrl('/shops'), () => problem(503, 'Магазины недоступны'), { once: true }));
		renderWithQuery(<StorefrontCatalogPage />);

		expect(await screen.findByRole('alert')).toHaveTextContent('Магазины недоступны');
		await user.click(screen.getByRole('button', { name: 'Повторить загрузку' }));
		expect(await screen.findByRole('link', { name: 'Открыть магазин «Чайная лавка»' })).toHaveAttribute('href', '/shops/merchant-a');
		expect(screen.getByRole('link', { name: 'Открыть магазин «Кофейня на углу»' })).toHaveAttribute('href', '/shops/merchant-b');
	});

	it('retries a failed product load and allows adding products to the cart', async () => {
		const user = userEvent.setup();
		server.use(http.get(
			shopUrl('/shops/merchant-a/products'),
			() => problem(503, 'Товары недоступны'),
			{ once: true },
		));
		renderStorefront();

		const products = within(await screen.findByRole('region', { name: 'Товары' }));
		expect(await products.findByRole('alert')).toHaveTextContent('Товары недоступны');
		expect(products.queryByRole('button', { name: 'В корзину: Чай сенча' })).not.toBeInTheDocument();
		await user.click(products.getByRole('button', { name: 'Повторить загрузку' }));

		await user.click(await products.findByRole('button', { name: 'В корзину: Чай сенча' }));
		expect(products.queryByRole('alert')).not.toBeInTheDocument();
		expect(screen.getByText('1 товар')).toBeInTheDocument();
	});

	it('keeps the cart while buyers are unavailable and allows checkout after retrying', async () => {
		const user = userEvent.setup();
		server.use(http.get(
			shopUrl('/customers'),
			() => problem(503, 'Покупатели недоступны'),
			{ once: true },
		));
		renderStorefront();

		expect(await screen.findByRole('alert')).toHaveTextContent('Покупатели недоступны');
		await user.click(await screen.findByRole('button', { name: 'В корзину: Чай сенча' }));
		expect(screen.getByText('1 товар')).toBeInTheDocument();
		const calculate = screen.getByRole('button', { name: 'Рассчитать итог' });
		expect(calculate).toBeDisabled();
		await user.click(screen.getByRole('button', { name: 'Повторить загрузку' }));

		await screen.findByRole('option', { name: 'Постоянный покупатель' });
		expect(screen.queryByRole('alert')).not.toBeInTheDocument();
		expect(screen.getByText('1 товар')).toBeInTheDocument();
		expect(calculate).toBeEnabled();
		await user.selectOptions(screen.getByLabelText('Демо-покупатель'), 'c-loyal');
		await user.click(calculate);

		const result = within(await screen.findByRole('status'));
		expect(result.getByText('Скидка 10%')).toBeInTheDocument();
		expect(result.getByText('Итого').nextElementSibling).toHaveTextContent(/^405\s₽$/);
	});

	it('restores the shop and quantities after a page reload and persists clearing the cart', async () => {
		const user = userEvent.setup();
		const storefront = renderStorefront('merchant-b');
		const coffee = await screen.findByRole('button', { name: 'В корзину: Кофе Эфиопия' });
		await user.click(coffee);
		await user.click(coffee);
		await user.click(screen.getByRole('button', { name: 'В корзину: Медная турка' }));
		storefront.unmount();

		const renderCart = () => renderWithQuery(
			<ShopCartProvider><StorefrontCartPage /></ShopCartProvider>,
		);
		const cart = renderCart();
		expect(screen.getByRole('heading', { name: 'Кофейня на углу' })).toBeInTheDocument();
		expect(screen.getByText(/^3\s580\s₽$/)).toBeInTheDocument();
		await user.click(screen.getByRole('button', { name: 'Очистить корзину' }));
		expect(screen.getByText('Корзина пуста.')).toBeInTheDocument();
		cart.unmount();

		renderCart();
		expect(screen.getByText('Корзина пуста.')).toBeInTheDocument();
	});

	it('keeps the cart empty after removing its last product and reopening the shop', async () => {
		const user = userEvent.setup();
		const storefront = renderStorefront();
		await user.click(await screen.findByRole('button', { name: 'В корзину: Чай сенча' }));
		await screen.findByRole('option', { name: 'Новый покупатель' });
		expect(screen.getByRole('button', { name: 'Рассчитать итог' })).toBeEnabled();

		await user.click(screen.getByRole('button', { name: 'Удалить: Чай сенча' }));
		expect(screen.getByText('Добавьте первый товар')).toBeInTheDocument();
		expect(screen.getByRole('button', { name: 'Рассчитать итог' })).toBeDisabled();
		storefront.unmount();

		renderStorefront();
		expect(await screen.findByText('Добавьте первый товар')).toBeInTheDocument();
		expect(screen.queryByRole('button', { name: 'Удалить: Чай сенча' })).not.toBeInTheDocument();
		expect(screen.getByRole('button', { name: 'Рассчитать итог' })).toBeDisabled();
	});

	it.each([
		{ label: 'malformed JSON', savedCart: '{' },
		{
			label: 'an invalid product quantity',
			savedCart: JSON.stringify({
				shop: { id: 'merchant-a', name: 'Чайная лавка', description: 'Чай и посуда' },
				lines: [{
					product: {
						id: 'tea-sencha',
						shop_id: 'merchant-a',
						name: 'Чай сенча',
						description: 'Зелёный чай',
						price: 45000,
					},
					quantity: 100,
				}],
			}),
		},
	])('recovers a usable empty cart from $label in storage', async ({ savedCart }) => {
		const user = userEvent.setup();
		const storageKey = 'wasmhooks.shop.cart';
		sessionStorage.setItem(storageKey, savedCart);
		renderStorefront();

		expect(await screen.findByText('Добавьте первый товар')).toBeInTheDocument();
		expect(sessionStorage.getItem(storageKey)).toBeNull();
		expect(screen.getByRole('button', { name: 'Рассчитать итог' })).toBeDisabled();

		await user.click(await screen.findByRole('button', { name: 'В корзину: Чай сенча' }));
		await screen.findByRole('option', { name: 'Новый покупатель' });
		expect(screen.getByText('1 товар')).toBeInTheDocument();
		expect(screen.getByRole('button', { name: 'Рассчитать итог' })).toBeEnabled();
	});

	it('adds products, changes quantities and calculates a discount for the selected buyer', async () => {
		const user = userEvent.setup();
		renderStorefront();
		expect(await screen.findByText('Добавьте первый товар')).toBeInTheDocument();

		await user.click(
			await screen.findByRole('button', { name: 'В корзину: Чай сенча' }),
		);
		await user.click(
			screen.getByRole('button', {
				name: 'Увеличить количество: Чай сенча',
			}),
		);
		await screen.findByRole('option', { name: 'Постоянный покупатель' });
		await user.selectOptions(
			screen.getByLabelText('Демо-покупатель'),
			'c-loyal',
		);
		await user.click(
			screen.getByRole('button', { name: 'Рассчитать итог' }),
		);

		const result = within(await screen.findByRole('status'));
		expect(result.getByText('Скидка 10%')).toBeInTheDocument();
		expect(result.getByText('ok')).toBeInTheDocument();
		expect(result.getByText('fallback=false')).toBeInTheDocument();
		expect(result.getByText(/^900\s₽$/)).toBeInTheDocument();
		expect(result.getByText(/^-90\s₽$/)).toBeInTheDocument();
		expect(result.getByText(/^810\s₽$/)).toBeInTheDocument();

		await user.click(screen.getByRole('button', { name: 'В корзину: Чай сенча' }));
		expect(screen.queryByText('Итого')).not.toBeInTheDocument();
		expect(screen.getByLabelText('Демо-покупатель')).toHaveValue('c-loyal');

		await user.click(
			screen.getByRole('button', {
				name: 'Уменьшить количество: Чай сенча',
			}),
		);
		await user.click(screen.getByRole('button', { name: 'Уменьшить количество: Чай сенча' }));
		expect(screen.queryByText('Скидка 10%')).not.toBeInTheDocument();
		expect(
			screen.getByRole('button', {
				name: 'Уменьшить количество: Чай сенча',
			}),
		).toBeDisabled();
	});

	it('prevents adding products while checkout is pending', async () => {
		const user = userEvent.setup();
		let finishCheckout!: () => void;
		const pendingCheckout = new Promise<void>((resolve) => {
			finishCheckout = resolve;
		});
		server.use(http.post(shopUrl('/shops/merchant-a/checkout'), async () => {
			await pendingCheckout;
		}));
		renderStorefront();

		const tea = await screen.findByRole('button', { name: 'В корзину: Чай сенча' });
		const honey = screen.getByRole('button', { name: 'В корзину: Липовый мёд' });
		await user.click(tea);
		await screen.findByRole('option', { name: 'Новый покупатель' });
		await user.click(screen.getByRole('button', { name: 'Рассчитать итог' }));

		try {
			expect(await screen.findByRole('button', { name: 'Рассчитываем…' })).toBeDisabled();
			await waitFor(() => {
				expect(tea).toBeDisabled();
				expect(honey).toBeDisabled();
			});
			await user.click(honey);
			expect(screen.getByText('1 товар')).toBeInTheDocument();
		} finally {
			finishCheckout();
		}

		const result = within(await screen.findByRole('status'));
		expect(result.getByText('Итого').nextElementSibling).toHaveTextContent(/^450\s₽$/);
		await waitFor(() => expect(honey).toBeEnabled());
		await user.click(honey);
		expect(screen.getByText('2 товара')).toBeInTheDocument();
		expect(screen.queryByText('Итого')).not.toBeInTheDocument();
	});

	it('recalculates for a different buyer using the updated cart', async () => {
		const user = userEvent.setup();
		const bodies: unknown[] = [];
		server.use(http.post(shopUrl('/shops/merchant-a/checkout'), async ({ request }) => {
			bodies.push(await request.clone().json());
		}));
		renderStorefront();

		const tea = await screen.findByRole('button', { name: 'В корзину: Чай сенча' });
		await user.click(tea);
		await screen.findByRole('option', { name: 'Постоянный покупатель' });
		const buyer = screen.getByLabelText('Демо-покупатель');
		await user.selectOptions(buyer, 'c-loyal');
		await user.click(screen.getByRole('button', { name: 'Рассчитать итог' }));
		expect(await screen.findByRole('status')).toHaveTextContent('Скидка 10%');

		await user.selectOptions(buyer, 'c-new');
		expect(screen.queryByText('Итого')).not.toBeInTheDocument();
		expect(screen.queryByText('Скидка 10%')).not.toBeInTheDocument();
		await user.click(tea);
		await user.click(screen.getByRole('button', { name: 'В корзину: Липовый мёд' }));
		await user.click(screen.getByRole('button', { name: 'Рассчитать итог' }));

		const result = within(await screen.findByRole('status'));
		expect(result.getByText('Для этого покупателя скидка не предусмотрена.')).toBeInTheDocument();
		expect(result.getByText('Итого').nextElementSibling).toHaveTextContent(/^1\s550\s₽$/);
		expect(bodies).toEqual([
			{ customer_id: 'c-loyal', items: [{ product_id: 'tea-sencha', quantity: 1 }] },
			{
				customer_id: 'c-new',
				items: [
					{ product_id: 'tea-sencha', quantity: 2 },
					{ product_id: 'honey-linden', quantity: 1 },
				],
			},
		]);
	});

	it('keeps the basket tied to one shop until it is cleared', async () => {
		const user = userEvent.setup();
		const storefront = renderStorefront();
		await user.click(
			await screen.findByRole('button', { name: 'В корзину: Чай сенча' }),
		);
		storefront.unmount();
		renderStorefront('merchant-b');

		const coffee = await screen.findByRole('button', {
			name: 'В корзину: Кофе Эфиопия',
		});
		expect(coffee).toBeDisabled();
		expect(screen.getByRole('status')).toHaveTextContent('Чайная лавка');
		await user.click(
			screen.getByRole('button', { name: 'Очистить корзину' }),
		);
		expect(coffee).toBeEnabled();
		await user.click(coffee);
		expect(
			screen.getByRole('heading', { name: 'Кофейня на углу' }),
		).toBeInTheDocument();
		await screen.findByRole('option', { name: 'Новый покупатель' });
		await user.click(screen.getByRole('button', { name: 'Рассчитать итог' }));
		const result = await screen.findByRole('status');
		expect(result).toHaveTextContent('Магазин пока не подключил скидки');
		expect(result).toHaveTextContent('no_handler');
		expect(result).toHaveTextContent('fallback=true');
	});

	it.each(['timeout', 'unavailable', 'error'])('keeps the cart and shows a zero discount for %s', async (outcome) => {
		const user = userEvent.setup();
		server.use(
			http.post(shopUrl('/shops/merchant-a/checkout'), () =>
				HttpResponse.json({
					shop_id: 'merchant-a',
					customer_id: 'c-new',
					lines: [
						{
							product_id: 'tea-sencha',
							name: 'Чай сенча',
							unit_price: 45000,
							quantity: 1,
							line_total: 45000,
						},
					],
					subtotal: 45000,
					discount: {
						percent: 0,
						amount: 0,
						fallback: true,
						reason: null,
						outcome,
					},
					total: 45000,
				}),
			),
		);
		renderStorefront();

		await user.click(
			await screen.findByRole('button', { name: 'В корзину: Чай сенча' }),
		);
		await screen.findByRole('option', { name: 'Новый покупатель' });
		await user.click(
			screen.getByRole('button', { name: 'Рассчитать итог' }),
		);

		const result = within(await screen.findByRole('status'));
		expect(result.getByText('Расчёт без скидки')).toBeInTheDocument();
		expect(result.getByText(/^0\s₽$/)).toBeInTheDocument();
		expect(result.getByText(outcome)).toBeInTheDocument();
		expect(result.getByText('fallback=true')).toBeInTheDocument();
		expect(result.getByText('Итого').nextElementSibling).toHaveTextContent(/^450\s₽$/);
		expect(screen.getByText('1 товар')).toBeInTheDocument();
		expect(screen.getByRole('button', { name: 'Удалить: Чай сенча' })).toBeEnabled();
		expect(screen.getByRole('button', { name: 'Пересчитать' })).toBeEnabled();
		expect(screen.queryByRole('alert')).not.toBeInTheDocument();
	});

	it('opens the selected merchant console without sending the installation key', async () => {
		const user = userEvent.setup();
		const tab = {
			opener: window,
			sessionStorage: { clear: vi.fn() },
			location: { href: '' },
			close: vi.fn(),
		};
		vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window);
		const authorization = vi.fn();
		server.use(
			http.post(
				shopUrl('/shops/merchant-b/console-sessions'),
				({ request }) => {
					authorization(request.headers.get('Authorization'));
					return HttpResponse.json(
						{
							token: 'demo+token',
							expires_at: '2026-11-23T16:00:00Z',
						},
						{ status: 201 },
					);
				},
			),
		);
		renderStorefront('merchant-b');
		await user.click(await screen.findByRole('button', { name: 'Мои скрипты' }));

		await waitFor(() =>
			expect(tab.location.href).toBe(
				`${window.location.origin}/tenant#token=demo%2Btoken`,
			),
		);
		expect(authorization).toHaveBeenCalledWith(null);
		expect(tab.opener).toBeNull();
		expect(tab.sessionStorage.clear).toHaveBeenCalledOnce();
	});

	it('shows an API error without clearing either console session and allows retrying', async () => {
		const user = userEvent.setup();
		server.use(
			http.post(
				shopUrl('/shops/merchant-a/checkout'),
				() => problem(401, 'Чекаут недоступен'),
				{ once: true },
			),
		);
		renderStorefront();

		await user.click(
			await screen.findByRole('button', { name: 'В корзину: Чай сенча' }),
		);
		await screen.findByRole('option', { name: 'Новый покупатель' });
		await user.click(
			screen.getByRole('button', { name: 'Рассчитать итог' }),
		);

		expect(await screen.findByRole('alert')).toHaveTextContent(
			'Чекаут недоступен',
		);
		expect(getToken('operator')).toBe('whk_test');
		expect(getToken('tenant')).toBe('tenant-test-token');
		await user.click(
			screen.getByRole('button', { name: 'Повторить расчёт' }),
		);
		expect(await screen.findByRole('status')).toHaveTextContent(
			'Для этого покупателя скидка не предусмотрена.',
		);
		expect(screen.queryByRole('alert')).not.toBeInTheDocument();
	});
});
