#ifndef MELDRT_ESP32_PORT_H
#define MELDRT_ESP32_PORT_H

#include <stddef.h>
#include <stdint.h>

const void *meldrt_esp_spawn(void (*entry)(void *), void *arg, uint32_t priority, size_t stack);
uint32_t meldrt_esp_cycle(void);
void meldrt_esp_sleep(uint32_t milliseconds);
void meldrt_esp_notify(const void *task);
void meldrt_esp_wait(void);
void meldrt_esp_complete(void);
void meldrt_esp_wait_done(void);
void meldrt_esp_write(const char *bytes, size_t length);
uint32_t meldrt_esp_uart_interrupts(void);

int ets_printf(const char *format, ...);

#endif
