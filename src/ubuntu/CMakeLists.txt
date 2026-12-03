cmake_minimum_required(VERSION 3.20)
project(yuragi_ubuntu LANGUAGES CXX)

# The tag this build belongs to (docs/UBUNTU.md §6): the input program reads
# ~/.local/share/yuragi-ime/versions/<tag>/engine.json. Release builds pass -DYURAGI_TAG=<tag>.
set(YURAGI_TAG "dev" CACHE STRING "the version tag compiled into the input program")
option(YURAGI_INPUT "Build the input program (needs the IBus library)" ON)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
get_filename_component(YURAGI_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../.." ABSOLUTE)

# The engine's default eat table, as the TIP has it (src/tip/CMakeLists.txt).
find_package(Python3 REQUIRED COMPONENTS Interpreter)
set(KEY_TABLE "${CMAKE_CURRENT_BINARY_DIR}/default_keymap.h")
file(GLOB KEYBOARD_FILES CONFIGURE_DEPENDS "${YURAGI_ROOT}/data/keyboards/*.json" "${YURAGI_ROOT}/data/nicola_*.json")
add_custom_command(OUTPUT "${KEY_TABLE}"
  COMMAND "${Python3_EXECUTABLE}" -m yuragi.ime.keymap "${KEY_TABLE}"
  WORKING_DIRECTORY "${YURAGI_ROOT}"
  DEPENDS "${YURAGI_ROOT}/yuragi/data/keymaps/ms-ime.json"
          "${YURAGI_ROOT}/yuragi/ime/keymap.py"
          "${YURAGI_ROOT}/yuragi/ime/commands.py"
          "${YURAGI_ROOT}/yuragi/chord/keys.py"
          ${KEYBOARD_FILES}
          "${YURAGI_ROOT}/yuragi/text.py"
  VERBATIM)
add_custom_target(ubuntu_key_table DEPENDS "${KEY_TABLE}")

# keys.json, embedded (docs/UBUNTU.md §4.2).
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/keys.json")
file(READ "${CMAKE_CURRENT_SOURCE_DIR}/keys.json" KEYS_JSON)
file(WRITE "${CMAKE_CURRENT_BINARY_DIR}/keys_json.h"
  "// Generated from src/ubuntu/keys.json.\n#pragma once\nconstexpr const char* kKeysJson = R\"KEYS(${KEYS_JSON})KEYS\";\n")

if(YURAGI_INPUT)
  find_package(PkgConfig REQUIRED)
  pkg_check_modules(IBUS REQUIRED IMPORTED_TARGET ibus-1.0)
  add_executable(yuragi-input main.cpp input.cpp input.h engine.cpp engine.h keys.h
    ../broker/broker_core.cpp ../broker/support.cpp)
  add_dependencies(yuragi-input ubuntu_key_table)
  target_include_directories(yuragi-input PRIVATE "${CMAKE_CURRENT_BINARY_DIR}" "${YURAGI_ROOT}/src/tip")
  target_compile_definitions(yuragi-input PRIVATE YURAGI_TAG="${YURAGI_TAG}")
  target_compile_options(yuragi-input PRIVATE -Wall -Wextra)
  target_link_libraries(yuragi-input PRIVATE PkgConfig::IBUS)
endif()

enable_testing()
# The key table without IBus: key values are made up from the names.
add_executable(keys_test tests/keys_test.cpp keys.h)
target_include_directories(keys_test PRIVATE "${CMAKE_CURRENT_BINARY_DIR}")
target_compile_options(keys_test PRIVATE -UNDEBUG -Wall -Wextra)
add_test(NAME keys COMMAND keys_test)
