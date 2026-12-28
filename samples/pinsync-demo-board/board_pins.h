#ifndef PINSYNC_DEMO_BOARD_PINS_H
#define PINSYNC_DEMO_BOARD_PINS_H

/*
 * PinSync Demo Board - Peripheral Node Pin Contract
 * This header is the single source of truth for firmware-bound pins.
 */

// SPI Sensor Interface
#define PIN_SPI_CS    10  // NET: SPI_CS_N
#define PIN_SPI_SCK   13  // NET: SPI_SCK
#define PIN_SPI_MISO  12  // NET: SPI_MISO
#define PIN_SPI_MOSI  11  // NET: SPI_MOSI
#define PIN_SPI_DRDY   2  // NET: SPI_DRDY_N

// UART Debug Interface
#define PIN_UART_TX   14  // NET: UART_TXD
#define PIN_UART_RX   15  // NET: UART_RXD

#endif // PINSYNC_DEMO_BOARD_PINS_H
