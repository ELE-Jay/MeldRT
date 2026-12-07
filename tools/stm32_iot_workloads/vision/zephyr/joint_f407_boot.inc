/* Board initialization and output halt for the two standalone F407 ports. */
extern uint32_t _data_begin, _data_end, _data_load, _bss_begin, _bss_end;
extern uint32_t _ramfunc_begin, _ramfunc_end, _ramfunc_load;
extern char end, _stack_top;
typedef void (*vector)(void);

void *_sbrk(ptrdiff_t bytes)
{
	static char *next = &end;
	char *previous = next;
	if (bytes > (&_stack_top - 4096) - next || bytes < &end - next) {
		return (void *)-1;
	}
	next += bytes;
	return previous;
}

static void finish(void)
{
	__asm volatile("cpsid i; dsb; bkpt #0" ::: "memory");
	for (;;) {
	}
}

static void initialize_board(const vector *table)
{
	__asm volatile("cpsid i" ::: "memory");
	REG32(0xe000ed08u) = (uintptr_t)table;
	REG32(0xe000ed88u) |= 15u << 20;
	__asm volatile("dsb; isb" ::: "memory");
	uint32_t *from = &_data_load;
	for (uint32_t *p = &_data_begin; p < &_data_end;) {
		*p++ = *from++;
	}
	from = &_ramfunc_load;
	for (uint32_t *p = &_ramfunc_begin; p < &_ramfunc_end;) {
		*p++ = *from++;
	}
	__asm volatile("dsb; isb" ::: "memory");
	for (uint32_t *p = &_bss_begin; p < &_bss_end;) {
		*p++ = 0;
	}
	iotosbench_f407_clock_init();
	iotosbench_f407_uart_init();
	if (BAUD != IOTOSBENCH_F407_UART_BAUD) {
		uint32_t control = UART2_CR1;
		UART2_CR1 = 0;
		UART2_BRR = (IOTOSBENCH_F407_PCLK1_HZ + BAUD / 2u) / BAUD;
		UART2_CR1 = control;
	}
	REG32(0xe000edfcu) |= BIT(24);
	REG32(0xe0001004u) = 0;
	REG32(0xe0001000u) |= 1;
	REG32(0xe000e284u) = BIT(6);
	*(volatile uint8_t *)(0xe000e400u + 38) = 0x40;
	REG32(0xe000e104u) = BIT(6);
}
