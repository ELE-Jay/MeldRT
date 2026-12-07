#include <zephyr/kernel.h>
#include <zephyr/sys/printk.h>

void __assert_func(const char *file, int line, const char *function, const char *expression);

void __assert_func(const char *file, int line, const char *function, const char *expression)
{
	printk("%s:%d: %s: assertion failed: %s\n", file, line, function, expression);
	k_panic();
}
