#!/usr/bin/env bash
set -euo pipefail
tree=$(realpath "${1:?usage: run_host_probes.sh DARLING_TREE}")
tests=$(dirname "$(realpath "$0")")
probes=(
    run_psynch_cvsignal_test.sh
    run_thread_switch_options_test.sh
    run_libkqueue_map_test.sh
    run_proc_pidpathinfo_test.sh
    run_large_io_test.sh
    run_vchroot_nofollow_test.sh
    run_vchroot_fast_dirs_test.sh
    run_vchroot_frames_miss_test.sh
    run_at_resolve_beneath_test.sh
    run_vchroot_root_readback_test.sh
    run_sim_host_identity_test.sh
    run_connectx_test.py
    run_sysctl_proc_test.sh
    run_sockopt_ip_numbering_test.sh
    run_proc_lp64_flag_test.sh
    run_madvise_zero_test.sh
    run_getdirentries_test.sh
    run_libkqueue_dirwatch_test.sh
    run_libkqueue_copyout_test.sh
    run_libkqueue_timer_now_test.sh
    run_libkqueue_user_trigger_test.sh
    run_libkqueue_changelist_error_test.sh
    run_libkqueue_user_enable_test.sh
    run_libkqueue_deleted_knote_test.sh
    run_libkqueue_signal_enable_test.sh
    run_libkqueue_listen_registry_test.sh
    run_dup2_kqueue_test.sh
    run_workloop_kick_pipe_test.sh
    run_rpc_retry_controllen_test.sh
    run_semaphore_restart_test.sh
    run_rpc_sender_test.sh
    run_execve_script_argv_test.sh
    run_dtape_thread_zero_init_test.sh
    run_stack_pool_test.sh
    run_sigexc_noserver_test.sh
    run_linux_ucontext_test.sh
    run_getentropy_errors_test.sh
    run_siginfo_layout_test.sh
    run_s2c_death_test.sh
    run_impersonate_hold_test.sh
    run_dserver_send_stall_test.sh
    run_dserver_eagain_gate_test.sh
    run_dserver_log_open_test.sh
    run_copyin_wrap_test.sh
    run_procmem_short_test.sh
    run_wait_timer_teardown_test.sh
    run_thread_suspend_dying_test.sh
    run_kqchan_teardown_test.sh
    run_errno_map_test.sh
    run_lseek_hole_data_test.sh
    run_statfs_frsize_test.sh
    run_unix_path_length_test.sh
    run_sendmsg_name_test.sh
    run_posix_spawn_attrs_test.sh
    run_getattrlist_vol_sizes_test.sh
    run_mig_object_guard_test.py
    run_proc_peer_stat_test.sh
    run_tpidrro_cached_reprotect_test.sh
    run_tpidrro_file_uuid_test.sh
    run_sim_names_test.sh
    run_image_of_address_test.sh
    run_vchroot_changes_test.sh
    run_alike_copies_test.py
    run_rpc_look_test.sh
    run_tpidrro_sha256_test.sh
    run_mldr_heap_test.sh
    run_vm_guard_mprotect_test.sh
    run_thread_end_test.sh
    run_workloop_close_test.sh
    run_workloop_rest_test.sh
    run_workloop_helpers_test.sh
    run_dserver_receive_once_test.sh
    run_dserver_shared_regions_test.sh
    run_dserver_fatal_altstack_test.sh
    run_fork_wait_dead_parent_test.sh
    run_dserver_kernel_sync_test.sh
    run_dserver_worker_catch_test.sh
    run_dserver_thread_leave_test.sh
    run_dserver_hook_guard_test.sh
    run_dserver_kqchan_eof_test.sh
    run_wq_batch_delivery_test.sh
    run_pselect_hires_test.sh
    run_dserver_unint_wait_test.sh
    run_vm_protect_unaligned_test.sh
    run_dserver_cputime_test.sh
)
for probe in "${probes[@]}"; do
    case "$probe" in
        *.py) python3 -B "$tests/$probe" "$tree" ;;
        *) bash "$tests/$probe" "$tree" ;;
    esac
done
printf 'Darling host probes PASS scripts=%s\n' "${#probes[@]}"
