#ifndef MELDRT_VISION_JOINT_F407_UART_H
#define MELDRT_VISION_JOINT_F407_UART_H

#include <errno.h>
#include <stddef.h>
#include "stm32f407zg_platform.h"

#define CONFIG_ARM 1
#define IS_ENABLED(option) (option)
#define BUILD_ASSERT(x) _Static_assert(x, #x)
#define ARRAY_SIZE(x) (sizeof(x) / sizeof((x)[0]))
#define MIN(a, b) ((a) < (b) ? (a) : (b))
#define MAX(a, b) ((a) > (b) ? (a) : (b))
#define BIT(n) (1u << (n))
#define DIV_ROUND_UP(a, b) (((a) + (b) - 1) / (b))
#define ARG_UNUSED(x) ((void)(x))
#define K_THREAD_STACK_DEFINE(name, size) static _Alignas(8) uint8_t name[size]
#define REG32(a) (*(volatile uint32_t *)(a))
#define UART2_SR REG32(0x40004400u)
#define UART2_DR REG32(0x40004404u)
#define UART2_BRR REG32(0x40004408u)
#define UART2_CR1 REG32(0x4000440cu)

static inline uint32_t k_cycle_get_32(void) { return REG32(0xe0001004u); }
static inline uint32_t k_cyc_to_us_floor32(uint32_t cycles) { return cycles / 168u; }

/* The two standalone ports use the same USART2 completion interrupt. */
struct device;
static const struct device *const uart = NULL;
static inline void uart_irq_tx_enable(const struct device *dev)
{
	ARG_UNUSED(dev);
	UART2_CR1 |= BIT(6);
}
static inline void uart_irq_tx_disable(const struct device *dev)
{
	ARG_UNUSED(dev);
	UART2_CR1 &= ~BIT(6);
}
static inline void uart_irq_update(const struct device *dev) { ARG_UNUSED(dev); }
static inline int uart_irq_tx_ready(const struct device *dev)
{
	ARG_UNUSED(dev);
	return (UART2_SR & BIT(7)) != 0;
}
static inline int uart_irq_tx_complete(const struct device *dev)
{
	ARG_UNUSED(dev);
	return (UART2_SR & BIT(6)) != 0;
}
static inline int uart_fifo_fill(const struct device *dev, const uint8_t *data, unsigned count)
{
	ARG_UNUSED(dev);
	if (count == 0) {
		return 0;
	}
	UART2_DR = data[0];
	return 1;
}

#endif
