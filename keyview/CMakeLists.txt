if (CONFIG_KEYVIEW)
  zephyr_library()
  zephyr_library_sources(keyview.c)
  # ZMK headers (zmk/event_manager.h and others) live in the app include folder.
  zephyr_include_directories(${APPLICATION_SOURCE_DIR}/include)
endif()
