<?php


$bootstrap = $argv[1]; $payloadFile = $argv[2];
require $bootstrap;
$payload = file_get_contents($payloadFile);
echo "BEFORE_UNSERIALIZE\n";
$obj = unserialize($payload);
echo "AFTER_UNSERIALIZE\n";

