# ##### session 480p_duty45 #####
read_lef /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/techlef/gf180mcu_fd_sc_mcu9t5v0__nom.tlef
read_lef /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/lef/gf180mcu_fd_sc_mcu9t5v0.lef
read_liberty /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/lib/gf180mcu_fd_sc_mcu9t5v0__ff_125C_3v60.lib
read_verilog /home/ubuntu/GitHub/gf180-tmds-tx/.loom/worktrees/issue-997/flow/tmds_serializer/netlist/tmds_serializer.synth.v
link_design tmds_serializer
create_clock -name clk_bit -period 3.7037 [get_ports clk_bit]
create_generated_clock -name clk_half -source [get_ports clk_bit] -edges {1 3 5} -edge_shift {0 -0.3704 0} [get_pins _61_/Q]
create_clock -name clk_pix -period 37.0370
set data [get_ports {tmds[*]}]
set_input_delay -max 2.3452 -clock clk_pix $data
set_input_delay -min 0 -clock clk_pix $data
set_output_delay 0 -clock clk_half [get_ports {ser[0]}]
set_output_delay 0 -clock clk_half -clock_fall [get_ports {ser[1]}]
set_input_delay 0 -clock clk_bit [get_ports rst]
set_driving_cell -lib_cell gf180mcu_fd_sc_mcu9t5v0__inv_1 -pin ZN [get_ports {tmds[*] rst}]
set_load 0.027252 [all_outputs]
puts "=== R2R_SETUP ==="
report_checks -path_delay max -from [get_clocks clk_half] -to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== R2R_HOLD ==="
report_checks -path_delay min -from [get_clocks clk_half] -to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== FULL_SETUP ==="
report_checks -path_delay max -rise_from [get_clocks clk_half] -rise_to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== FULL_HOLD ==="
report_checks -path_delay min -rise_from [get_clocks clk_half] -rise_to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== XFER_SETUP ==="
report_checks -path_delay max -from [get_pins _50_/CLK] -to [get_pins _47_/D] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== XFER_HOLD ==="
report_checks -path_delay min -from [get_pins _50_/CLK] -to [get_pins _47_/D] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== TMDS_SETUP ==="
report_checks -path_delay max -from [get_ports {tmds[*]}] -to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== TMDS_HOLD ==="
report_checks -path_delay min -from [get_ports {tmds[*]}] -to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== SER0_SETUP ==="
report_checks -path_delay max -to [get_ports {ser[0]}] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== SER1_SETUP ==="
report_checks -path_delay max -to [get_ports {ser[1]}] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== RECOVERY ==="
report_checks -path_group asynchronous -path_delay max -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== REMOVAL ==="
report_checks -path_group asynchronous -path_delay min -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== CHECK_SETUP ==="
check_setup -verbose
puts "=== LIMITS ==="
report_check_types -max_slew -max_capacitance -max_fanout -violators
puts "=== UNCONSTRAINED_PIX ==="
report_checks -unconstrained -path_delay max -to [get_pins _48_/D]
puts "=== END ==="
exit
# ##### session 480p_duty50 #####
read_lef /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/techlef/gf180mcu_fd_sc_mcu9t5v0__nom.tlef
read_lef /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/lef/gf180mcu_fd_sc_mcu9t5v0.lef
read_liberty /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/lib/gf180mcu_fd_sc_mcu9t5v0__ff_125C_3v60.lib
read_verilog /home/ubuntu/GitHub/gf180-tmds-tx/.loom/worktrees/issue-997/flow/tmds_serializer/netlist/tmds_serializer.synth.v
link_design tmds_serializer
create_clock -name clk_bit -period 3.7037 [get_ports clk_bit]
create_generated_clock -name clk_half -source [get_ports clk_bit] -edges {1 3 5} -edge_shift {0 0.0000 0} [get_pins _61_/Q]
create_clock -name clk_pix -period 37.0370
set data [get_ports {tmds[*]}]
set_input_delay -max 2.3452 -clock clk_pix $data
set_input_delay -min 0 -clock clk_pix $data
set_output_delay 0 -clock clk_half [get_ports {ser[0]}]
set_output_delay 0 -clock clk_half -clock_fall [get_ports {ser[1]}]
set_input_delay 0 -clock clk_bit [get_ports rst]
set_driving_cell -lib_cell gf180mcu_fd_sc_mcu9t5v0__inv_1 -pin ZN [get_ports {tmds[*] rst}]
set_load 0.027252 [all_outputs]
puts "=== R2R_SETUP ==="
report_checks -path_delay max -from [get_clocks clk_half] -to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== R2R_HOLD ==="
report_checks -path_delay min -from [get_clocks clk_half] -to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== FULL_SETUP ==="
report_checks -path_delay max -rise_from [get_clocks clk_half] -rise_to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== FULL_HOLD ==="
report_checks -path_delay min -rise_from [get_clocks clk_half] -rise_to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== XFER_SETUP ==="
report_checks -path_delay max -from [get_pins _50_/CLK] -to [get_pins _47_/D] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== XFER_HOLD ==="
report_checks -path_delay min -from [get_pins _50_/CLK] -to [get_pins _47_/D] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== TMDS_SETUP ==="
report_checks -path_delay max -from [get_ports {tmds[*]}] -to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== TMDS_HOLD ==="
report_checks -path_delay min -from [get_ports {tmds[*]}] -to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== SER0_SETUP ==="
report_checks -path_delay max -to [get_ports {ser[0]}] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== SER1_SETUP ==="
report_checks -path_delay max -to [get_ports {ser[1]}] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== RECOVERY ==="
report_checks -path_group asynchronous -path_delay max -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== REMOVAL ==="
report_checks -path_group asynchronous -path_delay min -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== CHECK_SETUP ==="
check_setup -verbose
puts "=== LIMITS ==="
report_check_types -max_slew -max_capacitance -max_fanout -violators
puts "=== UNCONSTRAINED_PIX ==="
report_checks -unconstrained -path_delay max -to [get_pins _48_/D]
puts "=== END ==="
exit
# ##### session 480p_duty55 #####
read_lef /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/techlef/gf180mcu_fd_sc_mcu9t5v0__nom.tlef
read_lef /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/lef/gf180mcu_fd_sc_mcu9t5v0.lef
read_liberty /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/lib/gf180mcu_fd_sc_mcu9t5v0__ff_125C_3v60.lib
read_verilog /home/ubuntu/GitHub/gf180-tmds-tx/.loom/worktrees/issue-997/flow/tmds_serializer/netlist/tmds_serializer.synth.v
link_design tmds_serializer
create_clock -name clk_bit -period 3.7037 [get_ports clk_bit]
create_generated_clock -name clk_half -source [get_ports clk_bit] -edges {1 3 5} -edge_shift {0 0.3704 0} [get_pins _61_/Q]
create_clock -name clk_pix -period 37.0370
set data [get_ports {tmds[*]}]
set_input_delay -max 2.3452 -clock clk_pix $data
set_input_delay -min 0 -clock clk_pix $data
set_output_delay 0 -clock clk_half [get_ports {ser[0]}]
set_output_delay 0 -clock clk_half -clock_fall [get_ports {ser[1]}]
set_input_delay 0 -clock clk_bit [get_ports rst]
set_driving_cell -lib_cell gf180mcu_fd_sc_mcu9t5v0__inv_1 -pin ZN [get_ports {tmds[*] rst}]
set_load 0.027252 [all_outputs]
puts "=== R2R_SETUP ==="
report_checks -path_delay max -from [get_clocks clk_half] -to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== R2R_HOLD ==="
report_checks -path_delay min -from [get_clocks clk_half] -to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== FULL_SETUP ==="
report_checks -path_delay max -rise_from [get_clocks clk_half] -rise_to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== FULL_HOLD ==="
report_checks -path_delay min -rise_from [get_clocks clk_half] -rise_to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== XFER_SETUP ==="
report_checks -path_delay max -from [get_pins _50_/CLK] -to [get_pins _47_/D] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== XFER_HOLD ==="
report_checks -path_delay min -from [get_pins _50_/CLK] -to [get_pins _47_/D] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== TMDS_SETUP ==="
report_checks -path_delay max -from [get_ports {tmds[*]}] -to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== TMDS_HOLD ==="
report_checks -path_delay min -from [get_ports {tmds[*]}] -to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== SER0_SETUP ==="
report_checks -path_delay max -to [get_ports {ser[0]}] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== SER1_SETUP ==="
report_checks -path_delay max -to [get_ports {ser[1]}] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== RECOVERY ==="
report_checks -path_group asynchronous -path_delay max -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== REMOVAL ==="
report_checks -path_group asynchronous -path_delay min -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== CHECK_SETUP ==="
check_setup -verbose
puts "=== LIMITS ==="
report_check_types -max_slew -max_capacitance -max_fanout -violators
puts "=== UNCONSTRAINED_PIX ==="
report_checks -unconstrained -path_delay max -to [get_pins _48_/D]
puts "=== END ==="
exit
# ##### session 480p_div #####
read_lef /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/techlef/gf180mcu_fd_sc_mcu9t5v0__nom.tlef
read_lef /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/lef/gf180mcu_fd_sc_mcu9t5v0.lef
read_liberty /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/lib/gf180mcu_fd_sc_mcu9t5v0__ff_125C_3v60.lib
read_verilog /home/ubuntu/GitHub/gf180-tmds-tx/.loom/worktrees/issue-997/flow/tmds_serializer/netlist/tmds_serializer.synth.v
link_design tmds_serializer
create_clock -name clk_bit -period 3.7037 [get_ports clk_bit]
set_input_delay 0 -clock clk_bit [get_ports rst]
set_driving_cell -lib_cell gf180mcu_fd_sc_mcu9t5v0__inv_1 -pin ZN [get_ports {tmds[*] rst}]
set_load 0.027252 [all_outputs]
puts "=== DIV_SETUP ==="
report_checks -path_delay max -from [get_pins _61_/CLK] -to [get_pins _61_/D] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== DIV_HOLD ==="
report_checks -path_delay min -from [get_pins _61_/CLK] -to [get_pins _61_/D] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== RST_DIV_SETUP ==="
report_checks -path_delay max -from [get_ports rst] -to [get_pins _61_/D] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== RST_DIV_HOLD ==="
report_checks -path_delay min -from [get_ports rst] -to [get_pins _61_/D] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== CHECK_SETUP ==="
check_setup -verbose
puts "=== LIMITS ==="
report_check_types -max_slew -max_capacitance -max_fanout -violators
puts "=== END ==="
exit
# ##### session 720p60_duty50 #####
read_lef /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/techlef/gf180mcu_fd_sc_mcu9t5v0__nom.tlef
read_lef /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/lef/gf180mcu_fd_sc_mcu9t5v0.lef
read_liberty /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/lib/gf180mcu_fd_sc_mcu9t5v0__ff_125C_3v60.lib
read_verilog /home/ubuntu/GitHub/gf180-tmds-tx/.loom/worktrees/issue-997/flow/tmds_serializer/netlist/tmds_serializer.synth.v
link_design tmds_serializer
create_clock -name clk_bit -period 1.3468 [get_ports clk_bit]
create_generated_clock -name clk_half -source [get_ports clk_bit] -edges {1 3 5} -edge_shift {0 0.0000 0} [get_pins _61_/Q]
create_clock -name clk_pix -period 13.4680
set data [get_ports {tmds[*]}]
set_input_delay -max 2.3452 -clock clk_pix $data
set_input_delay -min 0 -clock clk_pix $data
set_output_delay 0 -clock clk_half [get_ports {ser[0]}]
set_output_delay 0 -clock clk_half -clock_fall [get_ports {ser[1]}]
set_input_delay 0 -clock clk_bit [get_ports rst]
set_driving_cell -lib_cell gf180mcu_fd_sc_mcu9t5v0__inv_1 -pin ZN [get_ports {tmds[*] rst}]
set_load 0.027252 [all_outputs]
puts "=== R2R_SETUP ==="
report_checks -path_delay max -from [get_clocks clk_half] -to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== R2R_HOLD ==="
report_checks -path_delay min -from [get_clocks clk_half] -to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== FULL_SETUP ==="
report_checks -path_delay max -rise_from [get_clocks clk_half] -rise_to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== FULL_HOLD ==="
report_checks -path_delay min -rise_from [get_clocks clk_half] -rise_to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== XFER_SETUP ==="
report_checks -path_delay max -from [get_pins _50_/CLK] -to [get_pins _47_/D] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== XFER_HOLD ==="
report_checks -path_delay min -from [get_pins _50_/CLK] -to [get_pins _47_/D] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== TMDS_SETUP ==="
report_checks -path_delay max -from [get_ports {tmds[*]}] -to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== TMDS_HOLD ==="
report_checks -path_delay min -from [get_ports {tmds[*]}] -to [get_clocks clk_half] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== SER0_SETUP ==="
report_checks -path_delay max -to [get_ports {ser[0]}] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== SER1_SETUP ==="
report_checks -path_delay max -to [get_ports {ser[1]}] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== RECOVERY ==="
report_checks -path_group asynchronous -path_delay max -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== REMOVAL ==="
report_checks -path_group asynchronous -path_delay min -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== CHECK_SETUP ==="
check_setup -verbose
puts "=== LIMITS ==="
report_check_types -max_slew -max_capacitance -max_fanout -violators
puts "=== UNCONSTRAINED_PIX ==="
report_checks -unconstrained -path_delay max -to [get_pins _48_/D]
puts "=== END ==="
exit
# ##### session 720p60_div #####
read_lef /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/techlef/gf180mcu_fd_sc_mcu9t5v0__nom.tlef
read_lef /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/lef/gf180mcu_fd_sc_mcu9t5v0.lef
read_liberty /home/ubuntu/.ciel/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/lib/gf180mcu_fd_sc_mcu9t5v0__ff_125C_3v60.lib
read_verilog /home/ubuntu/GitHub/gf180-tmds-tx/.loom/worktrees/issue-997/flow/tmds_serializer/netlist/tmds_serializer.synth.v
link_design tmds_serializer
create_clock -name clk_bit -period 1.3468 [get_ports clk_bit]
set_input_delay 0 -clock clk_bit [get_ports rst]
set_driving_cell -lib_cell gf180mcu_fd_sc_mcu9t5v0__inv_1 -pin ZN [get_ports {tmds[*] rst}]
set_load 0.027252 [all_outputs]
puts "=== DIV_SETUP ==="
report_checks -path_delay max -from [get_pins _61_/CLK] -to [get_pins _61_/D] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== DIV_HOLD ==="
report_checks -path_delay min -from [get_pins _61_/CLK] -to [get_pins _61_/D] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== RST_DIV_SETUP ==="
report_checks -path_delay max -from [get_ports rst] -to [get_pins _61_/D] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== RST_DIV_HOLD ==="
report_checks -path_delay min -from [get_ports rst] -to [get_pins _61_/D] -group_path_count 1 -format full_clock_expanded -fields {slew cap fanout} -digits 4
puts "=== CHECK_SETUP ==="
check_setup -verbose
puts "=== LIMITS ==="
report_check_types -max_slew -max_capacitance -max_fanout -violators
puts "=== END ==="
exit
